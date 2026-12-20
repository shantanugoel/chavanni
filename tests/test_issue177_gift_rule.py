"""Issue #177: family gift matching rule (reviewer check A, commit 8c8ac5b).

All data is made up; figures are worked out from the fixed rule by hand.
"""

from __future__ import annotations

import random
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ca_world import World
from chavanni.core import clock
from chavanni.core.analytics.returns import (
    family_gift_match,
    portfolio_cashflows,
    returns_left_out,
    xirr,
)
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger

D = Decimal
TODAY = date(2026, 12, 20)
PAN_C = "WWWWW1234W"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _prices(w: World, inst: int) -> None:
    w.price(inst, "1000", on="2025-01-10")
    w.price(inst, "2000", on="2026-03-10")
    w.price(inst, "2200", on=TODAY.isoformat())


def _add_c(w: World) -> int:
    with write_tx(w.conn):
        w.conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES (?, 'C', 0, '2026-01-01')",
            (PAN_C,),
        )
    return w.account(PAN_C, "C1")


def _transfer_in(
    w: World,
    acc: int,
    inst: int,
    day: str,
    qty: str,
    amount: str,
    *,
    known: bool = True,
    orig: str = "2025-01-10",
    detail: dict | None = None,
) -> int:
    d = {"cost_known": known, "acquired_known": known}
    if known:
        d["original_acq_date"] = orig
    if detail:
        d.update(detail)
    return w.event(acc, inst, "TRANSFER_IN", day, qty, amount, detail=d)


def _monthly(w: World) -> dict[str, dict[str, str]]:
    with w.client() as client:
        ov = client.get("/api/overview").json()
    return {m["month_key"]: m for m in ov["monthly_cashflows"]}


def test_finding1_outsider_counterparty_accounts_never_pair(tmp_path: Path) -> None:
    # Missing amounts: two outsider rows must leave both legs as real flows, unknown returns.
    w = World(tmp_path / "missing")
    try:
        inst = w.instrument()
        _prices(w, inst)
        w.buy(w.acc_a, inst, "2025-01-10", "200", "200000")
        w.event(
            w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "100", "0",
            detail={"counter_bo_id": "1208160099999991"},
        )
        _transfer_in(
            w, w.acc_b, inst, "2026-03-20", "100", "0", known=False,
            detail={"counter_bo_id": "1208160099999992"},
        )
        ledger = load_ledger(w.conn, as_of=TODAY)
        left = returns_left_out(ledger)
        assert inst in left.xirr_ids and inst in left.twr_ids
        with w.client() as client:
            ov = client.get("/api/overview").json()
            assert ov["xirr_pct"] is None and ov["twr_pct"] is None
    finally:
        w.conn.close()

    # Amounts and dates known: both legs stay real cashflows and returns are exact.
    w = World(tmp_path / "known")
    try:
        inst = w.instrument()
        _prices(w, inst)
        w.buy(w.acc_a, inst, "2025-01-10", "200", "200000")
        w.event(
            w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "100", "200000",
            detail={"counter_bo_id": "1208160099999991"},
        )
        _transfer_in(
            w, w.acc_b, inst, "2026-03-15", "100", "200000", orig="2026-03-15",
            detail={"counter_bo_id": "1208160099999992"},
        )
        with w.client() as client:
            ov = client.get("/api/overview").json()
            assert ov["xirr_pct"] == "50.3"
        month = _monthly(w)["2026-03"]
        assert month["inflow"] == "200000.00"
        assert month["outflow"] == "200000.00"
    finally:
        w.conn.close()


def test_finding2_gift_and_return_same_day_are_inside_family(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        _prices(w, inst)
        w.buy(w.acc_a, inst, "2025-01-10", "100", "100000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "100", "200000")
        _transfer_in(w, w.acc_b, inst, "2026-03-12", "100", "100000")
        # Return and second gift, all on 2026-03-12.
        w.event(w.acc_b, inst, "TRANSFER_OUT", "2026-03-12", "100", "200000")
        _transfer_in(w, w.acc_a, inst, "2026-03-12", "100", "100000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-03-12", "100", "200000")
        _transfer_in(w, w.acc_b, inst, "2026-03-12", "100", "100000")
        ledger = load_ledger(w.conn, as_of=TODAY)
        flows = portfolio_cashflows(ledger, current_value=D("220000"))
        assert flows == [(date(2025, 1, 10), D("-100000")), (TODAY, D("220000"))]
        assert xirr(flows).rate_pct == D("50.1")
        assert inst not in returns_left_out(ledger).xirr_ids
        month = _monthly(w)["2026-03"]
        assert (month["inflow"], month["outflow"]) == ("0.00", "0.00")
        with w.client() as client:
            ov = client.get("/api/overview").json()
            assert ov["xirr_pct"] == "50.1"
            assert ov["twr_pct"] == "50.1"
    finally:
        w.conn.close()


def test_finding3_missing_cost_on_later_gift_does_not_break_clear_gifts(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        _prices(w, inst)
        acc_c = _add_c(w)
        w.buy(w.acc_a, inst, "2025-01-10", "200", "200000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "100", "200000")
        _transfer_in(w, w.acc_b, inst, "2026-03-10", "100", "100000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-06-10", "50", "100000")
        _transfer_in(w, acc_c, inst, "2026-06-10", "50", "0", known=False)
        w.event(acc_c, inst, "TRANSFER_OUT", "2026-07-10", "50", "100000")
        _transfer_in(w, w.acc_b, inst, "2026-07-10", "50", "0", known=False)
        monthly = _monthly(w)
        assert monthly["2026-03"]["outflow"] == "0.00"
        assert monthly["2026-06"]["outflow"] == "0.00"
        assert monthly["2026-07"]["outflow"] == "0.00"
        ledger = load_ledger(w.conn, as_of=TODAY)
        match = family_gift_match(ledger, TODAY)
        assert not match.ambiguous_instruments
    finally:
        w.conn.close()


def test_finding4_equal_units_pair_first_even_with_nearby_outsider(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        _prices(w, inst)
        w.buy(w.acc_a, inst, "2025-01-10", "200", "200000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "100", "200000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "50", "100000")
        _transfer_in(w, w.acc_b, inst, "2026-03-10", "100", "100000")
        with w.client() as client:
            ov = client.get("/api/overview").json()
            assert ov["xirr_pct"] == "55.4"
            assert ov["twr_pct"] == "50.1"
        assert _monthly(w)["2026-03"]["outflow"] == "100000.00"
        ledger = load_ledger(w.conn, as_of=TODAY)
        assert inst not in returns_left_out(ledger).xirr_ids
    finally:
        w.conn.close()


def test_finding5_split_between_debit_and_credit_compares_adjusted_units(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        _prices(w, inst)
        w.buy(w.acc_a, inst, "2025-01-10", "100", "100000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "100", "200000")
        w.action(inst, "SPLIT", "2026-03-12", "2", "1")
        _transfer_in(w, w.acc_b, inst, "2026-03-13", "200", "100000")
        ledger = load_ledger(w.conn, as_of=TODAY)
        flows = portfolio_cashflows(ledger, current_value=D("440000"))
        assert flows == [(date(2025, 1, 10), D("-100000")), (TODAY, D("440000"))]
        assert xirr(flows).rate_pct == D("114.4")
        assert inst not in returns_left_out(ledger).xirr_ids
        assert _monthly(w)["2026-03"]["outflow"] == "0.00"
    finally:
        w.conn.close()


def _build_random_family(
    root: Path,
    rng: random.Random,
    *,
    with_outside: bool,
    shuffle: bool,
) -> tuple[World, int, dict[str, str], Decimal]:
    """A small family with a known purchase and random equal-unit gifts inside the family."""
    labels = ["A", "B", "C"]
    total = 200
    balances = {"A": Decimal(200), "B": Decimal(0), "C": Decimal(0)}
    specs: list[tuple[str, str, str, str, str, str, dict | None]] = [
        ("buy", "A", "BUY", "2026-02-10", str(total), str(total * 1000), None)
    ]
    n_gifts = rng.randint(3, 7)
    for i in range(n_gifts):
        senders = [p for p in labels if balances[p] > 0]
        sender = rng.choice(senders)
        recipient = rng.choice([p for p in labels if p != sender])
        qty = rng.randint(1, int(balances[sender]))
        day = f"2026-03-{1 + i * 2:02d}"
        specs.append(
            (f"g{i}_out", sender, "TRANSFER_OUT", day, str(qty), str(qty * 2000), None)
        )
        specs.append(
            (
                f"g{i}_in",
                recipient,
                "TRANSFER_IN",
                day,
                str(qty),
                str(qty * 1000),
                {
                    "cost_known": True,
                    "acquired_known": True,
                    "original_acq_date": "2026-02-10",
                },
            )
        )
        balances[sender] -= Decimal(qty)
        balances[recipient] += Decimal(qty)
    if with_outside:
        senders = [p for p in labels if balances[p] > 0]
        sender = rng.choice(senders)
        qty = rng.randint(1, int(balances[sender]))
        specs.append(
            ("outside", sender, "TRANSFER_OUT", "2026-11-10", str(qty), str(Decimal(qty) * D("2200")), None)
        )
        balances[sender] -= Decimal(qty)
    final_value = sum(balances.values(), D("0")) * D("2200")

    w = World(root)
    inst = w.instrument()
    w.price(inst, "1000", on="2026-02-10")
    w.price(inst, "2200", on=TODAY.isoformat())
    acc_by_person = {"A": w.acc_a, "B": w.acc_b, "C": _add_c(w)}
    order = list(range(len(specs)))
    if shuffle:
        rng.shuffle(order)
    id_by_label: dict[str, str] = {}
    for idx in order:
        label, person, kind, day, qty, amount, detail = specs[idx]
        eid = w.event(
            acc_by_person[person], inst, kind, day, qty, amount, detail=detail
        )
        id_by_label[label] = str(eid)
    return w, inst, id_by_label, final_value


def test_random_family_inside_only_has_no_family_flow_and_matches_monthly(
    tmp_path: Path,
) -> None:
    for seed in range(1771, 1777):
        rng = random.Random(seed)
        w, inst, _ids, final_value = _build_random_family(
            tmp_path / f"inside{seed}", rng, with_outside=False, shuffle=False
        )
        try:
            ledger = load_ledger(w.conn, as_of=TODAY)
            flows = portfolio_cashflows(ledger, current_value=final_value)
            assert flows == [
                (date(2026, 2, 10), D("-200000")),
                (TODAY, final_value),
            ]
            assert inst not in returns_left_out(ledger).xirr_ids
            monthly = _monthly(w)
            inflow = sum(Decimal(m["inflow"]) for m in monthly.values())
            outflow = sum(Decimal(m["outflow"]) for m in monthly.values())
            external = portfolio_cashflows(ledger)
            assert inflow == -sum((a for d, a in external if a < 0), D("0"))
            assert outflow == sum((a for d, a in external if a > 0), D("0"))
        finally:
            w.conn.close()


def test_adding_an_outsider_transfer_changes_only_that_flow(tmp_path: Path) -> None:
    seed = 1773
    rng_a = random.Random(seed)
    w_inside, inst_a, ids_a, final_a = _build_random_family(
        tmp_path / "inside", rng_a, with_outside=False, shuffle=False
    )
    rng_b = random.Random(seed)
    w_out, inst_b, ids_b, final_b = _build_random_family(
        tmp_path / "outside", rng_b, with_outside=True, shuffle=False
    )
    try:
        led_a = load_ledger(w_inside.conn, as_of=TODAY)
        led_b = load_ledger(w_out.conn, as_of=TODAY)
        match_a = family_gift_match(led_a, TODAY)
        match_b = family_gift_match(led_b, TODAY)
        for key in ids_a:
            if key == "buy":
                continue
            assert match_a.inside_units.get(int(ids_a[key]), D("0")) == match_b.inside_units.get(
                int(ids_b[key]), D("0")
            )
        outside_id = int(ids_b["outside"])
        assert match_b.inside_units.get(outside_id, D("0")) == D("0")
        assert outside_id not in match_b.unclear_event_ids
        flows_a = portfolio_cashflows(led_a, current_value=final_a)
        flows_b = portfolio_cashflows(led_b, current_value=final_b)
        added = [f for f in flows_b if f not in flows_a and f[0] != TODAY]
        assert len(added) == 1 and added[0][0] == date(2026, 11, 10) and added[0][1] > 0
        monthly = _monthly(w_out)
        external = portfolio_cashflows(led_b)
        assert sum(Decimal(m["inflow"]) for m in monthly.values()) == -sum(
            (a for d, a in external if a < 0), D("0")
        )
        assert sum(Decimal(m["outflow"]) for m in monthly.values()) == sum(
            (a for d, a in external if a > 0), D("0")
        )
    finally:
        w_inside.conn.close()
        w_out.conn.close()


def test_shuffled_rows_give_the_same_result(tmp_path: Path) -> None:
    seed = 1774
    rng_a = random.Random(seed)
    w_a, _ia, ids_a, final_a = _build_random_family(
        tmp_path / "ordered", rng_a, with_outside=True, shuffle=False
    )
    rng_b = random.Random(seed)
    w_b, _ib, ids_b, final_b = _build_random_family(
        tmp_path / "shuffled", rng_b, with_outside=True, shuffle=True
    )
    try:
        led_a = load_ledger(w_a.conn, as_of=TODAY)
        led_b = load_ledger(w_b.conn, as_of=TODAY)
        ma = family_gift_match(led_a, TODAY)
        mb = family_gift_match(led_b, TODAY)
        assert ma.ambiguous_instruments == mb.ambiguous_instruments == frozenset()
        inside_a = {
            label: ma.inside_units.get(int(eid), D("0")) for label, eid in ids_a.items()
        }
        inside_b = {
            label: mb.inside_units.get(int(eid), D("0")) for label, eid in ids_b.items()
        }
        assert inside_a == inside_b
        assert sorted(portfolio_cashflows(led_a, current_value=final_a)) == sorted(
            portfolio_cashflows(led_b, current_value=final_b)
        )
        assert _monthly(w_a) == _monthly(w_b)
    finally:
        w_a.conn.close()
        w_b.conn.close()

def test_bonus_and_consolidation_between_debit_and_credit_use_adjusted_units(
    tmp_path: Path,
) -> None:
    # Bonus 1:1 between the debit and credit: 100 pre-bonus matches 200 after.
    w = World(tmp_path / "bonus")
    try:
        inst = w.instrument()
        _prices(w, inst)
        w.buy(w.acc_a, inst, "2025-01-10", "100", "100000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "100", "200000")
        w.action(inst, "BONUS", "2026-03-12", "1", "1")
        _transfer_in(w, w.acc_b, inst, "2026-03-13", "200", "100000")
        ledger = load_ledger(w.conn, as_of=TODAY)
        flows = portfolio_cashflows(ledger, current_value=D("440000"))
        assert flows == [(date(2025, 1, 10), D("-100000")), (TODAY, D("440000"))]
        assert inst not in returns_left_out(ledger).xirr_ids
    finally:
        w.conn.close()

    # Consolidation 2:1 between the debit and credit: 100 pre-consolidation matches 50 after.
    w = World(tmp_path / "consolidation")
    try:
        inst = w.instrument()
        _prices(w, inst)
        w.buy(w.acc_a, inst, "2025-01-10", "100", "100000")
        w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-03-10", "100", "200000")
        w.action(inst, "SPLIT", "2026-03-12", "1", "2")
        _transfer_in(w, w.acc_b, inst, "2026-03-13", "50", "50000")
        ledger = load_ledger(w.conn, as_of=TODAY)
        flows = portfolio_cashflows(ledger, current_value=D("110000"))
        assert flows == [(date(2025, 1, 10), D("-100000")), (TODAY, D("110000"))]
        assert inst not in returns_left_out(ledger).xirr_ids
    finally:
        w.conn.close()
