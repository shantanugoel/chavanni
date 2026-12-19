"""Fixes for the first fix check of PR #149 (#26 review C: F1-F4)."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ca_world import PAN_A, World, bump_far_ids
from chavanni.core import clock
from chavanni.core.analytics.returns import returns_left_out
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.corporate_actions import create_action, parse_draft
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    compute_unmatched_sales,
    load_ledger,
    replay_lots,
)
from test_import_undo_shared_rows import BO, cdsl

TODAY = date(2026, 12, 10)
ORIGIN = {"Origin": "https://localhost"}
D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


@pytest.fixture
def world(tmp_path: Path):
    w = bump_far_ids(World(tmp_path))
    yield w
    w.conn.close()


def _demat(world: World, ext: str = BO, pan: str = PAN_A) -> int:
    acc = world.account(pan, ext)
    with write_tx(world.conn):
        world.conn.execute("UPDATE accounts SET institution = 'CDSL' WHERE id = ?", (acc,))
    return acc


def _cdsl(ext: str, txns: list[tuple[str, str, str, str, str]], holdings: list[tuple[str, str, str]]) -> bytes:
    return (
        cdsl(txns, holdings)
        .replace(BO.encode(), ext.encode())
        .replace(b'"ABCDE1234F"', f'"{PAN_A}"'.encode())
    )


def _import(w: World, raw: bytes, name: str, pan: str = PAN_A):
    probe = preview_import(w.conn, raw, name)
    confirms = {u.account_key: pan for u in probe.unconfirmed_accounts}
    prev = preview_import(w.conn, raw, name, pan_confirmations=confirms)
    res = commit_import(
        w.conn,
        w.cfg,
        prev,
        raw,
        depository_answers={g.group_key: "add" for g in prev.depository_groups if g.needs_answer},
        pan_confirmations=confirms,
    )
    return res, prev


def _event_id(w: World, instrument_id: int, event_type: str, day: str) -> int:
    return int(
        w.conn.execute(
            "SELECT id FROM ledger_events WHERE instrument_id = ? AND event_type = ? AND trade_date = ? "
            "AND NOT EXISTS (SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' "
            "AND r.related_event_id = ledger_events.id) ORDER BY id DESC LIMIT 1",
            (instrument_id, event_type, day),
        ).fetchone()["id"]
    )


def _patch_row(w: World, event_id: int, body: dict[str, Any]):
    with w.client() as client:
        r = client.patch(f"/api/events/{event_id}", json=body, headers=ORIGIN)
        assert r.status_code == 200, r.text
        return r


def _holdings(w: World, as_of: date = TODAY):
    led = load_ledger(w.conn, as_of=as_of)
    rep = replay_lots(led)
    return led, rep, {h.instrument_id: h for h in compute_holdings(led, rep)}


# ---------------------------------------------------------------------------------------
# F1/F2 - only a matched own transfer whose units left before the effective date converts
# ---------------------------------------------------------------------------------------


def test_f1_gift_credit_after_split_entering_purchase_date_does_not_split_it_again(world: World) -> None:
    ext = "1208160011111111"
    _demat(world, ext)
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    raw = _cdsl(
        ext,
        [("10-06-2024", "INE000A01011", "CR", "100.000", "Off-Market transfer gift")],
        [("INE000A01011", "PARENT Ltd", "100.000")],
    )
    _import(world, raw, "gift.csv")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="SPLIT",
            ex_date="2020-06-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    world.price(parent, "200", on="2026-12-09")
    ev_id = _event_id(world, parent, "TRANSFER_IN", "2024-06-10")
    _patch_row(world, ev_id, {"cost_known": True, "amount": "10000"})
    ev_id = _event_id(world, parent, "TRANSFER_IN", "2024-06-10")
    _patch_row(world, ev_id, {"acquired_on": "2015-01-10"})
    led, _, held = _holdings(world)
    assert (held[parent].units, held[parent].cost_basis) == (D(100), D(10000))
    assert held[parent].market_value == D(20000)
    assert not [r for r in compute_reconcile(led) if r.status == "mismatch"]


def test_f1_opening_balance_after_split_with_earlier_date_is_not_split(world: World) -> None:
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    other = world.account(PAN_A, "A2")
    world.buy(other, parent, "2019-01-10", "10", "1000")
    ev = world.event(
        world.acc_a,
        parent,
        "OPENING_LOT",
        "2024-06-10",
        "100",
        "10000",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": True,
            "acquired_known": False,
        },
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="SPLIT",
            ex_date="2020-06-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    _patch_row(world, ev, {"acquired_on": "2015-01-10"})
    _, rep, held = _holdings(world)
    assert held[parent].units == D(120)
    assert held[parent].cost_basis == D(11000)
    assert sum((lot.remaining_units for lot in rep.open_lots), D(0)) == D(120)


def test_f2_gift_after_demerger_not_demerged_again_when_purchase_date_entered(world: World) -> None:
    ext = "1208160011111111"
    _demat(world, ext)
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    child = world.instrument(name="CHILD Ltd", isin="INE000A01029")
    raw = _cdsl(
        ext,
        [
            ("10-06-2024", "INE000A01011", "CR", "100.000", "Off-Market transfer gift"),
            ("10-06-2024", "INE000A01029", "CR", "100.000", "Off-Market transfer gift"),
        ],
        [("INE000A01011", "PARENT Ltd", "100.000"), ("INE000A01029", "CHILD Ltd", "100.000")],
    )
    _import(world, raw, "gift-both.csv")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="DEMERGER",
            ex_date="2020-06-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=child,
            new_cost_pct="20",
        ),
    )
    ev_id = _event_id(world, parent, "TRANSFER_IN", "2024-06-10")
    _patch_row(world, ev_id, {"cost_known": True, "amount": "10000"})
    ev_id = _event_id(world, parent, "TRANSFER_IN", "2024-06-10")
    _patch_row(world, ev_id, {"acquired_on": "2015-01-10"})
    _, _, held = _holdings(world)
    assert (held[parent].units, held[parent].cost_basis) == (D(100), D(10000))
    assert held[child].units == D(100) and held[child].cost_basis is None


def test_f2_opening_balance_after_demerger_creates_no_child(world: World) -> None:
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    child = world.instrument(name="CHILD Ltd", isin="INE000A01029")
    ev = world.event(
        world.acc_a,
        parent,
        "OPENING_LOT",
        "2024-06-10",
        "100",
        "10000",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": True,
            "acquired_known": False,
        },
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="DEMERGER",
            ex_date="2020-06-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=child,
            new_cost_pct="20",
        ),
    )
    _patch_row(world, ev, {"acquired_on": "2015-01-10"})
    _, _, held = _holdings(world)
    assert (held[parent].units, held[parent].cost_basis) == (D(100), D(10000))
    assert child not in held or held[child].units == 0


@pytest.mark.parametrize("kind", ["SPLIT", "BONUS", "MERGER", "DEMERGER"])
@pytest.mark.parametrize("row_kind", ["gift", "opening", "unmatched"])
def test_f1_f2_late_rows_hold_units_as_of_their_own_date(
    world: World, kind: str, row_kind: str
) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01029")
    row_day = "2024-06-10"
    if row_kind == "gift":
        ev = world.event(
            world.acc_a,
            old,
            "TRANSFER_IN",
            row_day,
            "100",
            "0",
            detail={"cdsl_depository_txn": True, "description": "Off-Market transfer gift"},
        )
    elif row_kind == "opening":
        ev = world.event(
            world.acc_a,
            old,
            "OPENING_LOT",
            row_day,
            "100",
            "10000",
            detail={
                "opening_balance_only": True,
                "demat_opening_balance": True,
                "cost_known": True,
                "acquired_known": False,
            },
        )
    else:
        ev = world.event(
            world.acc_a,
            old,
            "TRANSFER_IN",
            row_day,
            "100",
            "0",
            detail={"cost_known": False, "acquired_known": False},
        )
    if kind == "SPLIT":
        draft = parse_draft(
            instrument_id=old,
            action_kind="SPLIT",
            ex_date="2020-06-01",
            ratio_num="2",
            ratio_den="1",
        )
    elif kind == "BONUS":
        draft = parse_draft(
            instrument_id=old,
            action_kind="BONUS",
            ex_date="2020-06-01",
            ratio_num="1",
            ratio_den="1",
        )
    elif kind == "MERGER":
        draft = parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2020-06-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
        )
    else:
        draft = parse_draft(
            instrument_id=old,
            action_kind="DEMERGER",
            ex_date="2020-06-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
            new_cost_pct="20",
        )
    create_action(world.conn, draft)
    etype = "OPENING_LOT" if row_kind == "opening" else "TRANSFER_IN"
    if row_kind != "opening":
        _patch_row(world, ev, {"cost_known": True, "amount": "10000"})
        ev = _event_id(world, old, etype, row_day)
    # After a merger a row that still names the old share is about the shares as they were before.
    holder = new if kind == "MERGER" else old
    _, rep_before, held_before = _holdings(world)
    assert held_before[holder].units == D(100)
    assert held_before[holder].cost_basis == D(10000)
    _patch_row(world, ev, {"acquired_on": "2015-01-10"})
    _, rep_after, held_after = _holdings(world)
    assert {k: (v.units, v.cost_basis) for k, v in held_after.items()} == {
        k: (v.units, v.cost_basis) for k, v in held_before.items()
    }
    assert held_after[holder].units == D(100)
    assert held_after[holder].cost_basis == D(10000)


# ---------------------------------------------------------------------------------------
# F3 - a debit counts the debit account plus the same person's broker accounts only
# ---------------------------------------------------------------------------------------


def test_f3_two_demats_each_split_debit_and_credit_are_action_rows(world: World) -> None:
    ext1, ext2 = "1208160011111111", "1208160022222222"
    acc1, acc2 = _demat(world, ext1), _demat(world, ext2)
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01029")
    world.buy(acc1, old, "2020-01-10", "50", "5000")
    world.buy(acc2, old, "2020-01-10", "50", "5000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="SPLIT",
            ex_date="2025-01-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2025-01-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    for ext, qty in ((ext1, "100.000"), (ext2, "100.000")):
        raw = _cdsl(
            ext,
            [
                ("15-01-2025", "INE000A01011", "DR", "50.000", "Corporate Action Split"),
                ("15-01-2025", "INE000A01029", "CR", qty, "Corporate Action Split"),
            ],
            [("INE000A01029", "NEW Ltd", qty)],
        )
        _import(world, raw, f"split-{ext}.csv")
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[new].units, held[new].cost_basis) == (D(200), D(10000))


def test_f3_two_demats_merger_debit_and_credit_are_action_rows(world: World) -> None:
    ext1, ext2 = "1208160011111111", "1208160022222222"
    acc1, acc2 = _demat(world, ext1), _demat(world, ext2)
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01029")
    world.buy(acc1, old, "2015-01-10", "50", "5000")
    world.buy(acc2, old, "2015-01-10", "50", "5000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2025-06-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=new,
        ),
    )
    for ext, qty in ((ext1, "25.000"), (ext2, "25.000")):
        raw = _cdsl(
            ext,
            [
                ("15-06-2025", "INE000A01011", "DR", "50.000", "Corporate Action Merger"),
                ("15-06-2025", "INE000A01029", "CR", qty, "Corporate Action Merger"),
            ],
            [("INE000A01029", "NEW Ltd", qty)],
        )
        _import(world, raw, f"merger-{ext}.csv")
    led, rep, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[new].units, held[new].cost_basis) == (D(50), D(10000))
    assert not compute_unmatched_sales(led, rep)
    left = returns_left_out(led, rep, pan=PAN_A)
    assert not any("unmatched_disposal" in codes for codes in left.reasons.values())


# ---------------------------------------------------------------------------------------
# F4 - old-share transfers leaving on or after the effective date are already converted
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("out_day", "in_day"), [("2024-06-01", "2024-06-03"), ("2024-06-01", "2024-06-01"), ("2024-06-04", "2024-06-05")])
def test_f4_own_transfer_after_merger_moves_new_shares_not_old(
    world: World, out_day: str, in_day: str
) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01029")
    acc2 = world.account(PAN_A, "A2")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    world.event(world.acc_a, old, "TRANSFER_OUT", out_day, "100", "0")
    world.event(acc2, old, "TRANSFER_IN", in_day, "100", "0")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2024-06-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=new,
        ),
    )
    _, rep, held = _holdings(world, as_of=date(2026, 1, 1))
    assert old not in held or held[old].units == 0
    assert (held[new].units, held[new].cost_basis) == (D(50), D(10000))
    new_by_acc = {
        lot.account_id: sum((x.remaining_units for x in rep.open_lots if x.account_id == lot.account_id and x.instrument_id == new), D(0))
        for lot in rep.open_lots
        if lot.instrument_id == new
    }
    assert new_by_acc.get(world.acc_a, D(0)) == 0
    assert new_by_acc.get(acc2, D(0)) == D(50)
    assert not compute_unmatched_sales(load_ledger(world.conn, as_of=date(2026, 1, 1)), rep)


def test_f4_own_transfer_after_split_with_new_isin_moves_converted_shares(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01029")
    acc2 = world.account(PAN_A, "A2")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    world.event(world.acc_a, old, "TRANSFER_OUT", "2025-01-01", "100", "0")
    world.event(acc2, old, "TRANSFER_IN", "2025-01-03", "100", "0")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="SPLIT",
            ex_date="2025-01-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2025-01-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    _, rep, held = _holdings(world, as_of=date(2026, 1, 1))
    assert old not in held or held[old].units == 0
    assert (held[new].units, held[new].cost_basis) == (D(200), D(10000))
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == acc2), D(0)
    ) == D(200)


def test_f4_one_sided_out_after_merger_leaves_no_old_shares(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    world.event(world.acc_a, old, "TRANSFER_OUT", "2024-06-01", "100", "0")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2024-06-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=new,
        ),
    )
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert old not in held or held[old].units == 0
    assert new not in held or held[new].units == 0


def test_f4_one_sided_in_after_merger_becomes_new_shares_of_unknown_cost(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01029")
    acc2 = world.account(PAN_A, "A2")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    world.event(acc2, old, "TRANSFER_IN", "2024-06-03", "100", "0")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2024-06-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=new,
        ),
    )
    _, rep, held = _holdings(world, as_of=date(2026, 1, 1))
    # The old share doesn't exist any more, so both accounts hold new ones.
    assert old not in held or held[old].units == 0
    assert (held[new].units, held[new].cost_basis) == (D(100), None)
    (credited,) = [lot for lot in rep.open_lots if lot.account_id == acc2]
    assert (credited.instrument_id, credited.remaining_units, credited.cost_known) == (
        new,
        D(50),
        False,
    )


# ---------------------------------------------------------------------------------------
# Seeded test: without conversions, entering purchase dates changes no units or costs
# ---------------------------------------------------------------------------------------


def test_seeded_without_conversions_entered_dates_keep_units_costs_and_dates(tmp_path: Path) -> None:
    for seed in range(20):
        rng = random.Random(seed)
        w = bump_far_ids(World(tmp_path / f"prop-{seed}"))
        try:
            inst = w.instrument(name="Plain Ltd", isin="INE000A01011")
            accs = [w.acc_a, w.account(PAN_A, "A2")]
            events_info: dict[int, tuple[date, date]] = {}
            for acc in accs:
                w.buy(acc, inst, "2018-05-10", str(rng.randint(5, 25)), str(rng.randint(5, 25) * 100))
            # ordinary split and bonus
            split_ex = random.Random(seed + 100).choice(["2019-06-01", "2023-06-01"])
            bonus_ex = random.Random(seed + 200).choice(["2019-09-01", "2023-09-01"])
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=inst,
                    action_kind="SPLIT",
                    ex_date=split_ex,
                    ratio_num="2",
                    ratio_den="1",
                ),
            )
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=inst,
                    action_kind="BONUS",
                    ex_date=bonus_ex,
                    ratio_num="1",
                    ratio_den="2",
                ),
            )
            # late opening/credit rows with an entered original purchase date before both actions
            for i in range(rng.randint(1, 3)):
                acc = w.account(PAN_A, f"LATE{i}")
                day = rng.choice(["2020-01-10", "2024-06-10"])
                etype = rng.choice(["OPENING_LOT", "TRANSFER_IN"])
                qty = str(rng.randint(5, 30))
                amt = str(rng.randint(1000, 5000))
                detail: dict[str, Any] = {
                    "cost_known": True,
                    "acquired_known": True,
                    "original_acq_date": "2015-01-10",
                }
                if etype == "OPENING_LOT":
                    detail |= {"opening_balance_only": True, "demat_opening_balance": True}
                ev_id = w.event(acc, inst, etype, day, qty, amt, detail=detail)
                events_info[ev_id] = (date.fromisoformat("2015-01-10"), date.fromisoformat(day))
            led_with = load_ledger(w.conn, as_of=TODAY)
            # same ledger with purchase dates absent
            no_date_events = []
            for ev in led_with.events:
                if ev.id in events_info:
                    detail = dict(ev.detail)
                    detail.pop("original_acq_date", None)
                    detail["acquired_known"] = True
                    no_date_events.append(replace(ev, detail=detail))
                else:
                    no_date_events.append(ev)
            led_without = replace(led_with, events=no_date_events, memo={})
            rep_with = replay_lots(led_with)
            rep_without = replay_lots(led_without)

            def by_account_instrument(rep):
                out: dict[tuple[int, int], tuple[Decimal, Decimal]] = {}
                for lot in rep.open_lots:
                    if lot.remaining_units <= 0:
                        continue
                    key = (lot.account_id, lot.instrument_id)
                    units, cost = out.get(key, (D(0), D(0)))
                    out[key] = (units + lot.remaining_units, cost + lot.remaining_cost + lot.remaining_fees)
                return out

            assert by_account_instrument(rep_with) == by_account_instrument(rep_without), seed
            for lot in rep_with.open_lots:
                if lot.lot_id in events_info:
                    orig, _day = events_info[lot.lot_id]
                    assert lot.acq_date == orig, (seed, lot)
            for lot in rep_without.open_lots:
                if lot.lot_id in events_info:
                    _orig, day = events_info[lot.lot_id]
                    assert lot.acq_date == day, (seed, lot)
        finally:
            w.conn.close()
