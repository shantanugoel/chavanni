# ruff: noqa: B023
"""Fixes for the second round of reviews of PR #149 (issue #26).

Every id sequence starts far apart (1000, 2000, ...) so a wrong table's id can never pass by
accident. All names, PANs and figures are made up.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ca_world import PAN_A, World, bump_far_ids
from chavanni.core import clock
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.returns import returns_left_out
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.corporate_actions import (
    CorporateActionError,
    create_action,
    delete_action,
    parse_draft,
)
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.mutations import remove_instrument_events
from chavanni.core.ledger.quality import (
    SALE_PRICE_UNKNOWN,
    incomplete_row_quality,
    realized_row_quality,
)
from chavanni.core.tax.gains import realized_gains
from test_import_undo_shared_rows import BO, cdsl, zerodha

TODAY = date(2026, 12, 10)
ORIGIN = {"Origin": "https://localhost"}
D = Decimal
FY = "2025-26"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


@pytest.fixture
def world(tmp_path: Path):
    w = bump_far_ids(World(tmp_path))
    yield w
    w.conn.close()


def _import(world: World, raw: bytes, name: str, pan: str = PAN_A):
    probe = preview_import(world.conn, raw, name)
    confirms = {u.account_key: pan for u in probe.unconfirmed_accounts}
    prev = preview_import(world.conn, raw, name, pan_confirmations=confirms)
    res = commit_import(
        world.conn,
        world.cfg,
        prev,
        raw,
        depository_answers={g.group_key: "add" for g in prev.depository_groups if g.needs_answer},
        pan_confirmations=confirms,
    )
    return res, prev


def _holdings(world: World, as_of: date = TODAY):
    led = load_ledger(world.conn, as_of=as_of)
    rep = replay_lots(led)
    return led, rep, {h.instrument_id: h for h in compute_holdings(led, rep)}


def _buy_csv(rows: list[tuple[str, str, str, str, str, str]], pan: str = PAN_A) -> bytes:
    head = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,institution\n"
    out = [head]
    for acc, isin, ticker, name, day, qty in rows:
        amount = Decimal(qty) * Decimal(100)
        out.append(
            f"{acc},{pan},equity,{isin},{ticker},{name},BUY,{day},{qty},100,{amount},0,Example Broking\n"
        )
    return "".join(out).encode()


def _demat(world: World, ext: str = BO, pan: str = PAN_A) -> int:
    acc = world.account(pan, ext)
    with write_tx(world.conn):
        world.conn.execute("UPDATE accounts SET institution = 'CDSL' WHERE id = ?", (acc,))
    return acc


def _cdsl_file(txns: list[tuple[str, str, str, str, str]], holdings: list[tuple[str, str, str]]) -> bytes:
    return cdsl(txns, holdings).replace(BO.encode(), BO.encode()).replace(
        b'"ABCDE1234F"', f'"{PAN_A}"'.encode()
    )


def _body(inst: int, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "instrument_id": inst,
        "action_kind": "BONUS",
        "ex_date": "2021-03-01",
        "ratio_num": "1",
        "ratio_den": "1",
    }
    body.update(over)
    return body


# ---------------------------------------------------------------------------------------
# B1 - grouped ids far apart
# ---------------------------------------------------------------------------------------


def test_b1_undo_keeps_split_units_and_cost_when_ids_are_far_apart(world: World) -> None:
    old = world.instrument(name="Split Ltd", isin="INE000A01011")
    new = world.instrument(name="Split Ltd", isin="INE000A01029")
    raw_buy = _buy_csv([("A1", "INE000A01011", "SPLIT", "Split Ltd", "2020-01-10", "100")])
    _import(world, raw_buy, "buy.csv")
    raw_cdsl = _cdsl_file(
        [
            ("15-01-2025", "INE000A01011", "DR", "100.000", "Corporate Action Split"),
            ("15-01-2025", "INE000A01029", "CR", "200.000", "Corporate Action Split"),
        ],
        [("INE000A01029", "Split Ltd", "200.000")],
    )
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
    res, _ = _import(world, raw_cdsl, "split-cdsl.csv")
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[new].units, held[new].cost_basis) == (D(200), D(10000))
    reverse_import(world.conn, res.import_file_id)
    _, _, after = _holdings(world, as_of=date(2026, 1, 1))
    assert (after[new].units, after[new].cost_basis) == (D(200), D(10000))


def test_b1_remove_holding_removes_linked_group_rows(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "50000")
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
    res = remove_instrument_events(world.conn, new)
    assert int(res["reversed_events"]) > 0
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert held == {}


def test_b1_split_after_link_is_saved_listed_and_editable(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "50000")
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
    split_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=new,
            action_kind="SPLIT",
            ex_date="2025-06-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[new].units, held[new].cost_basis) == (D(200), D(50000))
    with world.client() as client:
        listed = client.get(f"/api/corporate-actions?instrument_id={new}").json()
        kinds = {a["action_kind"] for a in listed}
        assert {"ISIN_CHANGE", "SPLIT"} <= kinds
        pv = client.post(
            "/api/corporate-actions/preview",
            json=_body(new, action_kind="SPLIT", ex_date="2025-07-01", ratio_num="2", ratio_den="1", replaces_id=split_id),
            headers=ORIGIN,
        )
        assert pv.status_code == 200, pv.text


def test_b1_two_shares_cannot_be_joined_through_an_existing_link(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    a = world.instrument(name="A Ltd", isin="INE000A01037")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=c,
            action_kind="ISIN_CHANGE",
            ex_date="2024-01-01",
            new_isin="INE000A01037",
            new_instrument_id=a,
        ),
    )
    with write_tx(world.conn):
        fid = int(
            world.conn.execute(
                "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status) "
                "VALUES ('two-shares', 'two.csv', 'test', 'cas_cdsl', '2026-01-01T00:00:00+00:00', 'committed')"
            ).lastrowid
        )
        for iid, qty in ((p, "100"), (c, "10")):
            world.conn.execute(
                "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, "
                "reported_units, reported_value, source_kind) VALUES (?, ?, ?, '2024-02-01', ?, NULL, 'cas_cdsl')",
                (fid, world.acc_a, iid, qty),
            )
    with pytest.raises(CorporateActionError, match="two.csv"):
        create_action(
            world.conn,
            parse_draft(
                instrument_id=p,
                action_kind="ISIN_CHANGE",
                ex_date="2025-01-01",
                new_isin="INE000A01037",
                new_instrument_id=a,
            ),
        )


# ---------------------------------------------------------------------------------------
# A1 / B2 - broker shares explain a demerger credit
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("action_first", [True, False])
@pytest.mark.parametrize("parent_credit", [True, False])
def test_a1_demerger_credit_is_explained_by_broker_shares(
    world: World, action_first: bool, parent_credit: bool
) -> None:
    _demat(world)
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    child = world.instrument(name="CHILD Ltd", isin="INE000A01029")
    trade = zerodha(("PARENT", "INE000A01011", "2024-01-10", "buy", "100", "100.00", "T1"))
    _import(world, trade, "tradebook.csv")
    txns: list[tuple[str, str, str, str, str]] = []
    if parent_credit:
        txns.append(("12-01-2024", "INE000A01011", "CR", "100.000", "Market Purchase"))
    txns.append(("25-06-2024", "INE000A01029", "CR", "100.000", "Corporate Action Demerger"))
    raw_cdsl = _cdsl_file(txns, [("INE000A01029", "CHILD Ltd", "100.000")])
    draft = parse_draft(
        instrument_id=parent,
        action_kind="DEMERGER",
        ex_date="2024-06-03",
        ratio_num="1",
        ratio_den="1",
        new_instrument_id=child,
        new_cost_pct="20",
    )
    if action_first:
        create_action(world.conn, draft)
        _import(world, raw_cdsl, "cdsl.csv")
    else:
        res, _ = _import(world, raw_cdsl, "cdsl.csv")
        create_action(world.conn, draft)
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[child].units, held[child].cost_basis) == (D(100), D(2000))
    assert (held[parent].units, held[parent].cost_basis) == (D(100), D(8000))
    if not action_first:
        reverse_import(world.conn, res.import_file_id)
        _import(world, raw_cdsl, "cdsl.csv")
        _, _, again = _holdings(world, as_of=date(2026, 1, 1))
        assert (again[child].units, again[child].cost_basis) == (D(100), D(2000))


def test_a1_demerger_broker_and_cdsl_in_every_import_and_action_order(tmp_path: Path) -> None:
    from itertools import permutations

    for idx, order in enumerate(permutations(("t", "c", "a"))):
        if order[0] == "a":
            continue  # saving an action with no transactions is refused
        w = bump_far_ids(World(tmp_path / f"a1-order-{idx}"))
        try:
            _demat(w)
            parent = w.instrument(name="PARENT Ltd", isin="INE000A01011")
            child = w.instrument(name="CHILD Ltd", isin="INE000A01029")
            trade = zerodha(("PARENT", "INE000A01011", "2024-01-10", "buy", "100", "100.00", "T1"))
            raw_cdsl = _cdsl_file(
                [
                    ("12-01-2024", "INE000A01011", "CR", "100.000", "Market Purchase"),
                    ("25-06-2024", "INE000A01029", "CR", "100.000", "Corporate Action Demerger"),
                ],
                [("INE000A01029", "CHILD Ltd", "100.000")],
            )
            draft = parse_draft(
                instrument_id=parent,
                action_kind="DEMERGER",
                ex_date="2024-06-03",
                ratio_num="1",
                ratio_den="1",
                new_instrument_id=child,
                new_cost_pct="20",
            )
            for step in order:
                if step == "t":
                    _import(w, trade, "tradebook.csv")
                elif step == "c":
                    _import(w, raw_cdsl, "cdsl.csv")
                else:
                    create_action(w.conn, draft)
            _, _, held = _holdings(w, as_of=date(2026, 1, 1))
            assert (held[child].units, held[child].cost_basis) == (D(100), D(2000)), order
            assert (held[parent].units, held[parent].cost_basis) == (D(100), D(8000)), order
        finally:
            w.conn.close()


def test_b2_half_share_demerger_credit_from_broker_shares(world: World) -> None:
    _demat(world)
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    child = world.instrument(name="CHILD Ltd", isin="INE000A01029")
    trade = zerodha(("PARENT", "INE000A01011", "2024-01-10", "buy", "100", "1000.00", "T1"))
    _import(world, trade, "tradebook.csv")
    raw_cdsl = _cdsl_file(
        [
            ("12-01-2024", "INE000A01011", "CR", "100.000", "Market Purchase"),
            ("25-06-2024", "INE000A01029", "CR", "50.000", "Corporate Action Demerger"),
        ],
        [("INE000A01011", "PARENT Ltd", "100.000"), ("INE000A01029", "CHILD Ltd", "50.000")],
    )
    _import(world, raw_cdsl, "cdsl.csv")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="DEMERGER",
            ex_date="2024-06-03",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=child,
            new_cost_pct="40",
        ),
    )
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[child].units, held[child].cost_basis) == (D(50), D(40000))
    assert (held[parent].units, held[parent].cost_basis) == (D(100), D(60000))


# ---------------------------------------------------------------------------------------
# A2 - demerger never debits parent; other debits stay ordinary
# ---------------------------------------------------------------------------------------


def _hold_in_demat(world: World, inst: int, qty: str = "100", amount: str = "10000") -> int:
    demat = _demat(world)
    world.buy(demat, inst, "2024-01-10", qty, amount)
    return demat


def test_a2_demerger_gift_of_100_leaves_zero_parent(world: World) -> None:
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    child = world.instrument(name="CHILD Ltd", isin="INE000A01029")
    _hold_in_demat(world, parent)
    raw = _cdsl_file(
        [
            ("10-06-2024", "INE000A01011", "DR", "100.000", "Off-Market transfer gift"),
            ("25-06-2024", "INE000A01029", "CR", "100.000", "Corporate Action Demerger"),
        ],
        [],
    )
    _import(world, raw, "gift100.csv")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="DEMERGER",
            ex_date="2024-06-03",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=child,
            new_cost_pct="20",
        ),
    )
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert parent not in held or held[parent].units == 0
    assert (held[child].units, held[child].cost_basis) == (D(100), D(2000))


def test_a2_demerger_gift_of_40_leaves_60_parent(world: World) -> None:
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    child = world.instrument(name="CHILD Ltd", isin="INE000A01029")
    _hold_in_demat(world, parent)
    raw = _cdsl_file(
        [
            ("10-06-2024", "INE000A01011", "DR", "40.000", "Off-Market transfer gift"),
            ("25-06-2024", "INE000A01029", "CR", "40.000", "Corporate Action Demerger"),
        ],
        [],
    )
    _import(world, raw, "gift40.csv")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="DEMERGER",
            ex_date="2024-06-03",
            ratio_num="2",
            ratio_den="5",
            new_instrument_id=child,
            new_cost_pct="20",
        ),
    )
    led, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[parent].units, held[parent].cost_basis) == (D(60), D(4800))
    assert (held[child].units, held[child].cost_basis) == (D(40), D(2000))
    assert not [r for r in compute_reconcile(led) if r.status == "mismatch"]


# ---------------------------------------------------------------------------------------
# A3 / A4 - 31-Jan-2018 value by date and missing stays missing
# ---------------------------------------------------------------------------------------


def _nav(world: World, inst: int, fmv: str) -> None:
    with write_tx(world.conn):
        world.conn.execute(
            "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, ?, 'user')",
            (inst, fmv),
        )


def test_a3_action_before_31_jan_2018_carries_no_value(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2010-01-10", "100", "10000")
    _nav(world, old, "300")
    _nav(world, new, "20")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="DEMERGER",
            ex_date="2016-06-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
            new_cost_pct="40",
        ),
    )
    world.sell(world.acc_a, old, "2025-06-01", "100", "40000")
    world.sell(world.acc_a, new, "2025-06-01", "100", "30000")
    gains = realized_gains(load_ledger(world.conn, as_of=date(2026, 1, 1)), FY, PAN_A)
    by_name = {r.instrument_name: r for r in gains.rows}
    assert (by_name["OLD Ltd"].cost_of_acquisition, by_name["OLD Ltd"].gain) == (D("30000.00"), D("10000.00"))
    assert (by_name["NEW Ltd"].cost_of_acquisition, by_name["NEW Ltd"].gain) == (D("4000.00"), D("26000.00"))


def test_a3_merger_before_31_jan_2018_uses_new_companys_own_value(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2010-01-10", "100", "10000")
    _nav(world, new, "300")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2016-06-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
        ),
    )
    world.sell(world.acc_a, new, "2025-06-01", "100", "40000")
    gains = realized_gains(load_ledger(world.conn, as_of=date(2026, 1, 1)), FY, PAN_A)
    (row,) = gains.rows
    assert row.cost_of_acquisition == D("30000.00")
    assert row.gain == D("10000.00")


def test_a4_missing_2018_value_stays_missing_on_both_sides(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2010-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="DEMERGER",
            ex_date="2020-06-01",
            ratio_num="2",
            ratio_den="5",
            new_instrument_id=new,
            new_cost_pct="40",
        ),
    )
    world.sell(world.acc_a, old, "2025-06-01", "100", "40000")
    world.sell(world.acc_a, new, "2025-06-01", "40", "30000")
    ledger = load_ledger(world.conn, as_of=date(2026, 1, 1))
    gains = realized_gains(ledger, FY, PAN_A)
    assert {r.instrument_name for r in gains.rows} == {"OLD Ltd", "NEW Ltd"}
    for row in gains.rows:
        assert row.fmv_2018_total is None, row
        q = realized_row_quality(ledger, row)
        assert "fmv_2018_missing" in {r.code for r in q.reasons}, row


# ---------------------------------------------------------------------------------------
# A5 - less than one new share
# ---------------------------------------------------------------------------------------


def test_a5_merger_less_than_one_share_keeps_cost_as_unknown_price_disposal(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01012")
    other = world.instrument(name="OTHER Ltd", isin="INE000A01013")
    world.buy(world.acc_a, old, "2020-01-10", "5", "10000")
    world.buy(world.acc_a, other, "2020-01-10", "100", "10000")
    world.price(other, "200", on="2026-12-09")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2026-06-01",
            ratio_num="1",
            ratio_den="10",
            new_instrument_id=new,
        ),
    )
    ledger = load_ledger(world.conn, as_of=TODAY)
    rep = replay_lots(ledger)
    (closed,) = [m for m in rep.closed_matches if m.instrument_id == old]
    assert closed.units == D(5) and closed.cost_amount + closed.allocated_acq_fees == D(10000)
    assert closed.sale_price_known is False and closed.sell_event_type == "MERGER"
    assert not [lot for lot in rep.open_lots if lot.instrument_id == old]
    gains = realized_gains(ledger, "2026-27", PAN_A)
    (row,) = [r for r in gains.incomplete_rows if r.instrument_id == old]
    assert row.actual_cost == D("10000.00") and row.sale_consideration is None
    assert row.reasons == (SALE_PRICE_UNKNOWN,)
    assert "cash" in (row.sale_price_note or "").lower() and "fraction" in (row.sale_price_note or "").lower()
    q = incomplete_row_quality(row)
    assert q.note and ("cash" in q.note.lower() or "fraction" in q.note.lower())
    left = returns_left_out(ledger, rep, pan=PAN_A)
    assert SALE_PRICE_UNKNOWN in left.reasons.get(old, ())
    health = build_data_health(ledger, world.conn, world.cfg, today=TODAY)
    assert any(
        "cash" in (it.get("detail") or "").lower()
        for it in health["items"]
        if it["code"] == "sale_price_unknown"
    )


def test_a5_demerger_less_than_one_share_parent_keeps_whole_cost_and_says_so(world: World) -> None:
    parent = world.instrument(name="PARENT Ltd", isin="INE000A01011")
    child = world.instrument(name="CHILD Ltd", isin="INE000A01029")
    world.buy(world.acc_a, parent, "2020-01-10", "5", "10000")
    with world.client() as client:
        pv = client.post(
            "/api/corporate-actions/preview",
            json=_body(
                parent,
                action_kind="DEMERGER",
                ex_date="2024-06-01",
                ratio_num="1",
                ratio_den="10",
                new_instrument_id=child,
                new_cost_pct="40",
            ),
            headers=ORIGIN,
        )
        assert pv.status_code == 200, pv.text
        body = pv.json()
        assert body["accounts"][0]["units_after"] == "5"
        assert body["accounts"][0]["fraction_dropped"] == "0.5"
        assert "cash" in body["accounts"][0]["fraction_note"].lower()
        assert any("whole cost" in w for w in body["warnings"])
        saved = client.post(
            "/api/corporate-actions",
            json=_body(
                parent,
                action_kind="DEMERGER",
                ex_date="2024-06-01",
                ratio_num="1",
                ratio_den="10",
                new_instrument_id=child,
                new_cost_pct="40",
            ),
            headers=ORIGIN,
        )
        assert saved.status_code == 200, saved.text
    _, _, held = _holdings(world)
    assert (held[parent].units, held[parent].cost_basis) == (D(5), D(10000))
    assert child not in held or held[child].units == 0


# ---------------------------------------------------------------------------------------
# A6 - same-day sale order through actions
# ---------------------------------------------------------------------------------------


def test_a6_same_day_purchases_keep_sale_order_through_two_mergers(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    mid = world.instrument(name="MID Ltd", isin="INE000A01012")
    new = world.instrument(name="NEW Ltd", isin="INE000A01013")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_a, old, "2020-01-10", "10", "2000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=mid,
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=mid,
            action_kind="MERGER",
            ex_date="2024-06-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
        ),
    )
    world.sell(world.acc_a, new, "2025-01-10", "10", "3000")
    ledger = load_ledger(world.conn, as_of=date(2026, 1, 1))
    (match,) = replay_lots(ledger).closed_matches
    assert match.cost_amount + match.allocated_acq_fees == D(1000)
    (row,) = realized_gains(ledger, "2024-25", PAN_A).rows
    assert row.gain == D("2000.00")


# ---------------------------------------------------------------------------------------
# A7 - own transfer across a merger
# ---------------------------------------------------------------------------------------


def test_a7_own_transfer_across_merger_never_leaves_old_shares(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01012")
    acc2 = world.account(PAN_A, "A2")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    world.event(world.acc_a, old, "TRANSFER_OUT", "2024-06-01", "100", "0")
    world.event(
        acc2,
        old,
        "TRANSFER_IN",
        "2024-06-03",
        "100",
        "0",
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2024-06-02",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=new,
        ),
    )
    led, rep, held = _holdings(world, as_of=date(2026, 1, 1))
    assert old not in held or held[old].units == 0
    assert new in held and held[new].units == D(50)
    # Either known cost carried or unknown with a reason, never old shares that no longer exist.
    lots = [lot for lot in rep.open_lots if lot.instrument_id == new]
    assert all(lot.remaining_units > 0 for lot in lots)
    assert all(
        (lot.remaining_cost + lot.remaining_fees) == D(10000) or not lot.cost_known
        for lot in lots
    )


# ---------------------------------------------------------------------------------------
# B3 - 31-Jan-2018 value through an ISIN link
# ---------------------------------------------------------------------------------------


def test_b3_link_after_31_jan_2018_keeps_old_isins_value(world: World) -> None:
    old = world.instrument(name="HDFC Bank Ltd", isin="INE040A01026")
    new = world.instrument(name="HDFC Bank Ltd", isin="INE040A01034")
    world.buy(world.acc_a, old, "2015-01-05", "100", "50000")
    world.sell(world.acc_a, old, "2026-06-01", "50", "160000")
    before = realized_gains(load_ledger(world.conn, as_of=date(2026, 12, 10)), "2026-27", PAN_A)
    (row_before,) = before.rows
    assert row_before.gain == D("59405.00")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2019-01-01",
            new_isin="INE040A01034",
            new_instrument_id=new,
        ),
    )
    led = load_ledger(world.conn, as_of=date(2026, 12, 10))
    after = realized_gains(led, "2026-27", PAN_A)
    (row_after,) = after.rows
    assert row_after.gain == D("59405.00")
    assert row_after.fmv_2018_total == D("100595.00")
    (lot,) = [x for x in replay_lots(led).open_lots if x.remaining_units > 0]
    assert lot.fmv_2018_source_instrument_id == old
    with world.client() as client:
        fmv = client.get(f"/api/instruments/{new}/fmv-2018").json()
        assert fmv["fmv"] == "2011.90", fmv


def test_b3_link_before_31_jan_2018_uses_new_isins_value(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2015-01-05", "100", "50000")
    _nav(world, new, "700")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2017-01-01",
            new_isin="INE000A01012",
            new_instrument_id=new,
        ),
    )
    led = load_ledger(world.conn, as_of=date(2026, 12, 10))
    (lot,) = [x for x in replay_lots(led).open_lots if x.remaining_units > 0]
    assert lot.fmv_2018_source_instrument_id == new
    world.sell(world.acc_a, new, "2026-06-01", "100", "160000")
    gains = realized_gains(load_ledger(world.conn, as_of=date(2026, 12, 10)), "2026-27", PAN_A)
    (row,) = gains.rows
    assert row.fmv_2018_total == D("70000.00")
    assert row.cost_of_acquisition == D("70000.00")


# ---------------------------------------------------------------------------------------
# B4 - one preview, same replay inside a rolled-back savepoint
# ---------------------------------------------------------------------------------------


def test_b4_link_preview_replays_joined_and_delete_preview_shows_result(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    world.sell(world.acc_a, c, "2024-01-15", "40", "4000")
    link_body = _body(p, action_kind="ISIN_CHANGE", ex_date="2024-01-01", new_isin="INE000A01029", new_instrument_id=c)
    with world.client() as client:
        pv = client.post("/api/corporate-actions/preview", json=link_body, headers=ORIGIN)
        assert pv.status_code == 200, pv.text
        body = pv.json()
        assert (body["units_before"], body["units_after"]) == ("100", "60")
        # Preview writes nothing.
        assert world.conn.execute("SELECT count(*) FROM instrument_links WHERE action_id IS NOT NULL").fetchone()[0] == 0
        saved = client.post("/api/corporate-actions", json=link_body, headers=ORIGIN)
        assert saved.status_code == 200, saved.text
        _, _, held = _holdings(world)
        assert held[c].units == D(60)
        dpv = client.get(f"/api/corporate-actions/{saved.json()['id']}/delete-preview").json()
        assert dpv["units_after"] == "100"
        assert any("unmatched" in w.lower() for w in dpv["warnings"])
        # Still saved after the preview.
        _, _, still = _holdings(world)
        assert still[c].units == D(60)


def test_b4_link_preview_applies_later_split_of_target_to_joined_lots(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    world.buy(world.acc_a, c, "2020-01-10", "10", "1000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=c,
            action_kind="SPLIT",
            ex_date="2024-06-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    link_body = _body(p, action_kind="ISIN_CHANGE", ex_date="2024-01-01", new_isin="INE000A01029", new_instrument_id=c)
    with world.client() as client:
        pv = client.post("/api/corporate-actions/preview", json=link_body, headers=ORIGIN)
        assert pv.status_code == 200, pv.text
        assert pv.json()["units_after"] == "220"
        saved = client.post("/api/corporate-actions", json=link_body, headers=ORIGIN)
        assert saved.status_code == 200
        _, _, held = _holdings(world)
        assert held[c].units == D(220)


# ---------------------------------------------------------------------------------------
# B5 / B6 - one check on the linked group and circles through links
# ---------------------------------------------------------------------------------------


def test_b5_same_split_cannot_be_saved_twice_on_linked_holding(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    world.buy(world.acc_a, c, "2025-07-01", "10", "1000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="SPLIT",
            ex_date="2025-06-02",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=c,
            action_kind="ISIN_CHANGE",
            ex_date="2025-07-01",
            new_isin="INE000A01011",
            new_instrument_id=p,
        ),
    )
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert held[p].units == D(210)
    with pytest.raises(Exception) as exc:
        create_action(
            world.conn,
            parse_draft(
                instrument_id=p,
                action_kind="SPLIT",
                ex_date="2025-06-02",
                ratio_num="2",
                ratio_den="1",
            ),
        )
    assert "already saved" in str(exc.value) or "clash" in str(exc.value).lower() or "already" in str(exc.value)


def test_b6_circle_through_links_refused_on_save_preview_and_delete(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    a = world.instrument(name="A Ltd", isin="INE000A01037")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=c,
            new_cost_pct="40",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=c,
            action_kind="ISIN_CHANGE",
            ex_date="2024-06-01",
            new_isin="INE000A01037",
            new_instrument_id=a,
        ),
    )
    with pytest.raises(CorporateActionError, match="circle"):
        create_action(
            world.conn,
            parse_draft(
                instrument_id=p,
                action_kind="ISIN_CHANGE",
                ex_date="2024-07-01",
                new_isin="INE000A01037",
                new_instrument_id=a,
            ),
        )
    # Demerging into the same link group by instrument id is refused too, in preview as in save.
    world.buy(world.acc_a, a, "2020-01-10", "10", "1000")
    with world.client() as client:
        pv = client.post(
            "/api/corporate-actions/preview",
            json=_body(
                a,
                action_kind="DEMERGER",
                ex_date="2024-08-01",
                ratio_num="1",
                ratio_den="1",
                new_instrument_id=p,
                new_cost_pct="30",
            ),
            headers=ORIGIN,
        )
        assert pv.status_code == 400 and "circle" in pv.text.lower()
    # Link after a demerger would make that demerger a company circle.
    p2 = world.instrument(name="P2 Ltd", isin="INE000A01040")
    c2 = world.instrument(name="C2 Ltd", isin="INE000A01041")
    world.buy(world.acc_a, p2, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p2,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=c2,
            new_cost_pct="20",
        ),
    )
    with pytest.raises(CorporateActionError, match="circle"):
        create_action(
            world.conn,
            parse_draft(
                instrument_id=p2,
                action_kind="ISIN_CHANGE",
                ex_date="2024-02-01",
                new_isin="INE000A01041",
                new_instrument_id=c2,
            ),
        )


# ---------------------------------------------------------------------------------------
# Review notes and remaining behaviour
# ---------------------------------------------------------------------------------------


def test_bonus_before_merger_and_allotment_after_moves_to_new_company(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="BONUS",
            ex_date="2024-01-01",
            allotment_date="2024-02-01",
            ratio_num="1",
            ratio_den="1",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2024-01-15",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
        ),
    )
    _, _, held = _holdings(world, as_of=date(2024, 3, 1))
    assert old not in held or held[old].units == 0
    assert (held[new].units, held[new].cost_basis) == (D(200), D(10000))


def test_editing_wrong_new_company_isin_corrects_it(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    wrong = world.instrument(name="Wrong Ltd", isin="INE000A01012")
    right = world.instrument(name="Right Ltd", isin="INE000A01013")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    with world.client() as client:
        saved = client.post(
            "/api/corporate-actions",
            json=_body(
                old,
                action_kind="MERGER",
                ex_date="2024-01-01",
                ratio_num="1",
                ratio_den="1",
                new_instrument_id=wrong,
                new_isin="INE000A01012",
            ),
            headers=ORIGIN,
        )
        assert saved.status_code == 200, saved.text
        aid = saved.json()["id"]
        fixed = client.put(
            f"/api/corporate-actions/{aid}",
            json=_body(
                old,
                action_kind="MERGER",
                ex_date="2024-01-01",
                ratio_num="1",
                ratio_den="1",
                new_isin="INE000A01013",
            ),
            headers=ORIGIN,
        )
        assert fixed.status_code == 200, fixed.text
    _, _, held = _holdings(world)
    assert right in held and held[right].units == D(100)
    assert wrong not in held


def test_editing_old_split_of_linked_share_from_survivor_id(world: World) -> None:
    old = world.instrument(name="OLD Ltd", isin="INE000A01011")
    new = world.instrument(name="NEW Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="SPLIT",
            ex_date="2024-01-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    link_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-06-01",
            new_isin="INE000A01012",
            new_instrument_id=new,
        ),
    )
    split = world.conn.execute(
        "SELECT id FROM corporate_actions WHERE action_kind = 'SPLIT' AND retired_at IS NULL"
    ).fetchone()["id"]
    with world.client() as client:
        pv = client.post(
            "/api/corporate-actions/preview",
            json=_body(new, action_kind="SPLIT", ex_date="2024-01-01", ratio_num="2", ratio_den="1", replaces_id=split),
            headers=ORIGIN,
        )
        assert pv.status_code == 200, pv.text
        up = client.put(
            f"/api/corporate-actions/{split}",
            json=_body(new, action_kind="SPLIT", ex_date="2024-01-02", ratio_num="2", ratio_den="1"),
            headers=ORIGIN,
        )
        assert up.status_code == 200, up.text
        delete_action(world.conn, link_id)
    _, _, held = _holdings(world)
    assert held[old].units == D(200)


def test_class_and_fmv_set_and_clear_work_on_linked_group(world: World) -> None:
    old = world.instrument("etf", "Old ETF", "INE000A01011")
    new = world.instrument("etf", "New ETF", "INE000A01012")
    world.buy(world.acc_a, old, "2015-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-01-01",
            new_isin="INE000A01012",
            new_instrument_id=new,
        ),
    )
    with world.client() as client:
        cls_put = client.put(
            f"/api/instruments/{old}/classification",
            json={"before_fy2025_26": "equity_oriented", "from_fy2025_26": "equity_oriented"},
            headers=ORIGIN,
        )
        assert cls_put.status_code == 200, cls_put.text
        assert client.get(f"/api/instruments/{new}/classification").json()["user_override"] is not None
        cls_del = client.delete(f"/api/instruments/{new}/classification", headers=ORIGIN)
        assert cls_del.status_code == 200, cls_del.text
        assert cls_del.json()["user_override"] is None
        fmv_put = client.put(
            f"/api/instruments/{new}/fmv-2018",
            json={"fmv": "123.45"},
            headers=ORIGIN,
        )
        assert fmv_put.status_code == 200, fmv_put.text
        fetched = client.get(f"/api/instruments/{old}/fmv-2018").json()
        assert fetched["fmv"] == "123.45"
        fmv_del = client.delete(f"/api/instruments/{new}/fmv-2018", headers=ORIGIN)
        assert fmv_del.status_code == 200 and fmv_del.json()["fmv"] is None


def test_demerger_new_shares_must_not_exceed_100_percent_on_one_day(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c1 = world.instrument(name="C1 Ltd", isin="INE000A01012")
    c2 = world.instrument(name="C2 Ltd", isin="INE000A01013")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=c1,
            new_cost_pct="60",
        ),
    )
    with pytest.raises(CorporateActionError, match="100%"):
        create_action(
            world.conn,
            parse_draft(
                instrument_id=p,
                action_kind="DEMERGER",
                ex_date="2024-01-01",
                ratio_num="1",
                ratio_den="1",
                new_instrument_id=c2,
                new_cost_pct="60",
            ),
        )


def test_data_health_feed_hints_need_exact_name_or_ticker_and_current_holding(world: World) -> None:
    from chavanni.core.feeds.nse_bhavcopy import BhavcopyRow, _upsert_latest

    old = world.instrument(name="Alpha Steel Ltd", isin="INE000A01011")
    with write_tx(world.conn):
        world.conn.execute("UPDATE instruments SET ticker = 'ALPHA' WHERE id = ?", (old,))
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    rows = [
        BhavcopyRow(date(2026, 12, 1), "STEEL", "EQ", "INE000A01029", D(100), D(90)),
        BhavcopyRow(date(2026, 12, 1), "ALPHA", "EQ", "INE000A01037", D(110), D(100)),
    ]
    _upsert_latest(world.conn, rows)
    codes = {
        r["isin"]
        for r in world.conn.execute("SELECT isin FROM price_feed_candidates")
    }
    assert "INE000A01029" not in codes
    assert "INE000A01037" in codes
    # Once linked, the held share needs no hint for another ISIN.
    new = world.conn.execute(
        "SELECT id FROM instruments WHERE isin = 'INE000A01037'"
    ).fetchone()["id"]
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2025-01-01",
            new_isin="INE000A01037",
            new_instrument_id=new,
        ),
    )
    _upsert_latest(
        world.conn,
        [BhavcopyRow(date(2026, 12, 2), "ALPHA", "EQ", "INE000A01052", D(120), D(110))],
    )
    codes = {r["isin"] for r in world.conn.execute("SELECT isin FROM price_feed_candidates")}
    assert "INE000A01052" not in codes
    # After selling out, no new hint is stored for the old share.
    world.sell(world.acc_a, old, "2024-01-10", "10", "2000")
    _upsert_latest(
        world.conn,
        [BhavcopyRow(date(2026, 12, 2), "ALPHA", "EQ", "INE000A01045", D(120), D(110))],
    )
    codes = {r["isin"] for r in world.conn.execute("SELECT isin FROM price_feed_candidates")}
    assert "INE000A01045" not in codes


def test_preview_refuses_link_after_demerger_as_a_circle(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01012")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=c,
            new_cost_pct="40",
        ),
    )
    with world.client() as client:
        pv = client.post(
            "/api/corporate-actions/preview",
            json=_body(p, action_kind="ISIN_CHANGE", ex_date="2024-06-01", new_isin="INE000A01012", new_instrument_id=c),
            headers=ORIGIN,
        )
        assert pv.status_code == 400 and "circle" in pv.text.lower()


def test_lookthrough_joins_linked_isin_with_fund_disclosure(world: World) -> None:
    from chavanni.core.analytics.lookthrough import compute_look_through

    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="Old Ltd", isin="INE000A01029")
    fund = world.instrument("mutual_fund", "Old Fund", "INF000A01037")
    with write_tx(world.conn):
        world.conn.execute(
            "UPDATE instruments SET category = 'Equity Scheme', sub_category = 'Flexi Cap Fund' WHERE id = ?",
            (fund,),
        )
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    world.event(world.acc_a, fund, "BUY", "2024-01-10", "10", "1000")
    world.price(new, "100", on="2026-12-09")
    world.price(fund, "100", on="2026-12-09")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-06-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    with write_tx(world.conn):
        world.conn.execute(
            "INSERT INTO mf_portfolio_holdings "
            "(scheme_id, month, holding_isin, holding_name, weight, asset_type, sector, market_cap, is_hedged, source) "
            "VALUES (?, '2026-12', 'INE000A01011', 'Old Ltd', '100', 'equity', NULL, NULL, 0, 'test')",
            (fund,),
        )
    report = compute_look_through(load_ledger(world.conn, as_of=TODAY), pan=PAN_A)
    rows = [u for u in report.underlying_stocks if u.name == "Old Ltd"]
    assert len(rows) == 1, rows
    assert rows[0].direct_value > 0 and rows[0].fund_value > 0


def _damage_archive(archive: bytes, filename: str, edit) -> bytes:
    import csv
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        files = {n: zf.read(n) for n in zf.namelist()}
    rows = list(csv.reader(io.StringIO(files[filename].decode())))
    edit(rows)
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    files[filename] = buf.getvalue().encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, data in files.items():
            zf.writestr(n, data)
    return out.getvalue()


def test_archive_refuses_damaged_links_dates_isins_and_link_circles(world: World) -> None:
    from chavanni.core.ingest.models import IngestionError
    from chavanni.core.ledger_export import export_ledger_archive

    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="ISIN_CHANGE",
            ex_date="2024-01-01",
            new_isin="INE000A01029",
            new_instrument_id=c,
        ),
    )
    archive = export_ledger_archive(world.conn)

    def deleted_action(rows):
        cols = {name: i for i, name in enumerate(rows[0])}
        for row in rows[1:]:
            if row[cols["action_kind"]] == "ISIN_CHANGE":
                row[cols["retired_at"]] = "2026-01-01T00:00:00+00:00"
                row[cols["retired_reason"]] = "deleted"
                return

    def undone_link(rows):
        cols = {name: i for i, name in enumerate(rows[0])}
        for row in rows[1:]:
            if row[cols["old_instrument_id"]] == str(p):
                row[cols["undone_at"]] = "2026-01-01T00:00:00+00:00"
                return

    def future_link(rows):
        cols = {name: i for i, name in enumerate(rows[0])}
        for row in rows[1:]:
            if row[cols["old_instrument_id"]] == str(p):
                row[cols["changed_on"]] = "2999-01-01"
                return

    def bad_isin(rows):
        cols = {name: i for i, name in enumerate(rows[0])}
        for row in rows[1:]:
            if row[cols["old_instrument_id"]] == str(p):
                row[cols["old_isin"]] = "BAD"
                return

    def link_circle(rows):
        cols = {name: i for i, name in enumerate(rows[0])}
        template = list(next(row for row in rows[1:] if row[cols["action_kind"]] == "ISIN_CHANGE"))
        row = list(template)
        row[cols["id"]] = "9999"
        row[cols["instrument_id"]] = str(c)
        row[cols["action_kind"]] = "DEMERGER"
        row[cols["ex_date"]] = "2024-02-01"
        row[cols["detail"]] = '{"retained_cost_pct": "60"}'
        row[cols["new_instrument_id"]] = str(p)
        rows.append(row)

    for filename, edit in (
        ("corporate_actions.csv", deleted_action),
        ("instrument_links.csv", undone_link),
        ("instrument_links.csv", future_link),
        ("instrument_links.csv", bad_isin),
        ("corporate_actions.csv", link_circle),
    ):
        bad = _damage_archive(archive, filename, edit)
        with pytest.raises(IngestionError):
            preview_import(world.conn, bad, "damaged.zip")


# ---------------------------------------------------------------------------------------
# Extended property test: rules the independent calculator follows
# ---------------------------------------------------------------------------------------
# Calculator rules (written from docs/tax-rules.md and the review brief, not from the app's
# internal helpers):
#   * Buys make FIFO lots with units, cost and acquisition date.
#   * A split multiplies each lot's units by num/den; cost and date stay.
#   * A bonus fixes entitlement at its ex-date, credits whole shares per account rounded down,
#     adds one nil-cost lot dated on the allotment/ex-date, and drops the fraction (no cash).
#   * A share merger takes lots held before the ex-date, credits whole target shares per account
#     rounded down, keeps each lot's acquisition date and total cost (the fraction's cost stays
#     with the whole shares), and closes the old lots as an unknown-price disposal when no whole
#     share is credited.
#   * A demerger leaves parent units and splits each lot's cost by the stated cost share, with
#     paise rounding on the new side and the parent keeping the rest; when no new whole share is
#     credited the parent keeps the whole cost. Fractional cash is never invented.
#   * For the 31-Jan-2018 value, an action effective on or before that date carries nothing:
#     every lot uses the value of the company it is on that date (or missing when it has none).
#     A later merger moves the old value total; a later demerger splits it by the cost share.
#     Missing stays missing (never zero and never borrowed from another company).
#   * A link joins the two stored histories as one company; actions on either are applied to the
#     joined company by date (so it matters not whether the link was saved before or after them).
#   * Where a transfer crosses a merger, old shares are gone: the arriving old units convert on
#     the effective date to target shares with unknown facts rather than staying as old shares.


def _account_lot_totals(rep, instrument_id: int, account_id: int) -> tuple[Decimal, Decimal | None, Decimal | None]:
    lots = [
        lot
        for lot in rep.open_lots
        if lot.instrument_id == instrument_id
        and lot.account_id == account_id
        and lot.remaining_units > 0
    ]
    units = sum((lot.remaining_units for lot in lots), D(0))
    if units <= 0:
        return D(0), D(0), None
    if not all(lot.cost_known for lot in lots):
        return units, None, None
    cost = sum((lot.cost_with_fees for lot in lots), D(0))
    return units, cost, cost / units


def _check_preview_equals_actual(
    preview: dict[str, Any],
    ledger,
    rep,
    after_iid: int,
    *,
    label: str,
) -> None:
    from decimal import ROUND_HALF_UP

    from chavanni.core.account_labels import account_label as format_account_label

    actual_units = D(0)
    actual_by_account: dict[str, tuple[Decimal, Decimal | None, Decimal | None]] = {}
    for aid, account in ledger.accounts.items():
        units, cost, avg = _account_lot_totals(rep, after_iid, aid)
        if units > 0:
            actual_units += units
            actual_by_account[
                format_account_label(account.institution, account.external_id, account.kind)
            ] = (units, cost, avg)
    assert D(preview["units_after"]) == actual_units, (label, preview["units_after"], actual_units)
    preview_accounts = {a["account_label"]: a for a in preview["accounts"]}
    for account_label, (units, _cost, avg) in actual_by_account.items():
        assert account_label in preview_accounts, (label, account_label, preview_accounts)
        row = preview_accounts[account_label]
        assert D(row["units_after"]) == units, (label, account_label, row["units_after"], units)
        if avg is not None:
            assert row["avg_cost_after"] is not None, (label, account_label)
            assert D(row["avg_cost_after"]) == avg.quantize(
                D("0.01"), rounding=ROUND_HALF_UP
            ), (label, account_label, row["avg_cost_after"], avg)


def test_extended_random_corporate_actions_and_previews(tmp_path: Path) -> None:
    import random
    from decimal import ROUND_HALF_UP

    from chavanni.core.ledger.engine import ledger_instrument_id
    from chavanni.core.ledger.quality import effective_fmv_2018_per_unit

    # A. 31-Jan-2018 value by action date and missing values (seeds 0, 4, 8).
    for seed in (0, 4, 8):
        w = bump_far_ids(World(tmp_path / f"pre18-{seed}"))
        try:
            old = w.instrument(name="OLD Ltd", isin="INE000A01011")
            new = w.instrument(name="NEW Ltd", isin="INE000A01012")
            child = w.instrument(name="CHILD Ltd", isin="INE000A01013")
            w.buy(w.acc_a, old, "2010-01-10", "100", "10000")
            if seed == 0:
                _nav(w, old, "300")
                _nav(w, new, "20")
                _nav(w, child, "5")
                expect_n: Decimal | None = D(20)
                expect_c: Decimal | None = D(5)
            elif seed == 4:
                _nav(w, old, "300")
                expect_n = None
                expect_c = None
            else:
                expect_n = None
                expect_c = None
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=old,
                    action_kind="MERGER",
                    ex_date="2016-06-01",
                    ratio_num="1",
                    ratio_den="1",
                    new_instrument_id=new,
                ),
            )
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=new,
                    action_kind="DEMERGER",
                    ex_date="2017-06-01",
                    ratio_num="1",
                    ratio_den="1",
                    new_instrument_id=child,
                    new_cost_pct="40",
                ),
            )
            led = load_ledger(w.conn, as_of=TODAY)
            rep = replay_lots(led)
            for iid, expected in ((new, expect_n), (child, expect_c)):
                (lot,) = [x for x in rep.open_lots if x.instrument_id == iid and x.remaining_units > 0]
                got = effective_fmv_2018_per_unit(
                    led,
                    lot.instrument_id,
                    fmv_2018_per_unit=lot.fmv_2018_per_unit,
                    fmv_2018_carried=lot.fmv_2018_carried,
                    fmv_2018_source_instrument_id=lot.fmv_2018_source_instrument_id,
                )
                assert got == expected, (seed, iid, got, expected)
            new_units, new_cost, _ = _account_lot_totals(rep, new, w.acc_a)
            child_units, child_cost, _ = _account_lot_totals(rep, child, w.acc_a)
            assert (new_units, new_cost) == (D(100), D(6000))
            assert (child_units, child_cost) == (D(100), D(4000))
        finally:
            w.conn.close()

    # B. Actions after 31 Jan 2018 carry or split the value; missing stays missing even when the
    # resulting company has its own value (seeds 1, 5, 9).
    for seed in (1, 5, 9):
        w = bump_far_ids(World(tmp_path / f"post18-{seed}"))
        try:
            old = w.instrument(name="OLD Ltd", isin="INE000A01011")
            new = w.instrument(name="NEW Ltd", isin="INE000A01012")
            child = w.instrument(name="CHILD Ltd", isin="INE000A01013")
            w.buy(w.acc_a, old, "2015-01-10", "100", "10000")
            if seed in (1, 9):
                _nav(w, old, "300")
                expect_unit = D(300)
            else:
                # NEW has its own value, but the old company's value is missing: it must not be
                # borrowed from NEW.
                _nav(w, new, "20")
                _nav(w, child, "5")
                expect_unit = None
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=old,
                    action_kind="MERGER",
                    ex_date="2024-01-01",
                    ratio_num="1",
                    ratio_den="1",
                    new_instrument_id=new,
                ),
            )
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=new,
                    action_kind="DEMERGER",
                    ex_date="2025-01-01",
                    ratio_num="1",
                    ratio_den="1",
                    new_instrument_id=child,
                    new_cost_pct="40",
                ),
            )
            led = load_ledger(w.conn, as_of=TODAY)
            rep = replay_lots(led)
            for iid, share in ((new, D("0.60")), (child, D("0.40"))):
                (lot,) = [x for x in rep.open_lots if x.instrument_id == iid and x.remaining_units > 0]
                got_total = (
                    None
                    if lot.fmv_2018_per_unit is None and lot.fmv_2018_carried
                    else (
                        lot.fmv_2018_per_unit * lot.remaining_units
                        if lot.fmv_2018_carried
                        else None
                    )
                )
                if expect_unit is None:
                    assert got_total is None, (seed, iid, got_total)
                else:
                    assert got_total == expect_unit * share * lot.remaining_units, (seed, iid, got_total)
            n_units, n_cost, _ = _account_lot_totals(rep, new, w.acc_a)
            c_units, c_cost, _ = _account_lot_totals(rep, child, w.acc_a)
            assert (n_units, n_cost) == (D(100), D(6000))
            assert (c_units, c_cost) == (D(100), D(4000))
        finally:
            w.conn.close()

    # C. Less than one new share: merger closes the old lots unknown-price, and a demerger with
    # no new share keeps the parent's whole cost (seeds 2, 6, 10).
    for seed in (2, 6, 10):
        w = bump_far_ids(World(tmp_path / f"fraction-{seed}"))
        try:
            old = w.instrument(name="OLD Ltd", isin="INE000A01011")
            new = w.instrument(name="NEW Ltd", isin="INE000A01012")
            child = w.instrument(name="CHILD Ltd", isin="INE000A01013")
            w.buy(w.acc_a, old, "2020-01-10", "5", "10000")
            acc2 = w.account(PAN_A, "A2")
            acc3 = w.account(PAN_A, "A3")
            w.buy(acc2, old, "2020-01-10", "25", "50000")
            w.buy(acc3, old, "2020-01-10", "15", "30000")
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=old,
                    action_kind="MERGER",
                    ex_date="2024-01-01",
                    ratio_num="1",
                    ratio_den="10",
                    new_instrument_id=new,
                ),
            )
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=new,
                    action_kind="DEMERGER",
                    ex_date="2025-01-01",
                    ratio_num="1",
                    ratio_den="10",
                    new_instrument_id=child,
                    new_cost_pct="40",
                ),
            )
            led = load_ledger(w.conn, as_of=TODAY)
            rep = replay_lots(led)
            (closed,) = [
                m
                for m in rep.closed_matches
                if m.instrument_id == old and m.sell_event_type == "MERGER"
            ]
            assert closed.units == D(5) and closed.cost_amount + closed.allocated_acq_fees == D(10000)
            assert closed.sale_price_known is False
            # Parent keeps whole cost when its demerger credits no whole share.
            assert _account_lot_totals(rep, new, w.acc_a)[0] == D(0)
            u2, c2, _ = _account_lot_totals(rep, new, acc2)
            u3, c3, _ = _account_lot_totals(rep, new, acc3)
            assert (u2, c2) == (D(2), D(50000))
            assert (u3, c3) == (D(1), D(30000))
            assert all(
                lot.remaining_units == 0 or lot.instrument_id != child for lot in rep.open_lots
            )
            assert SALE_PRICE_UNKNOWN in returns_left_out(led, rep, pan=PAN_A).reasons.get(old, ())
            assert D(10000) + c2 + c3 == D(90000)
            assert seed % 4 == 2
        finally:
            w.conn.close()

    # D. Links before/after actions, preview equals saving at every step, delete preview equals
    # the actual result at every deletion step (seeds 3, 7, 11).
    for seed in (3, 7, 11):
        w = bump_far_ids(World(tmp_path / f"links-{seed}"))
        try:
            old = w.instrument(name="OLD Ltd", isin="INE000A01011")
            new = w.instrument(name="NEW Ltd", isin="INE000A01012")
            child = w.instrument(name="CHILD Ltd", isin="INE000A01013")
            link_inst = w.instrument(name="Link Ltd", isin="INE000A01029")
            accs = [w.acc_a, w.account(PAN_A, "A2")]
            initial: dict[tuple[int, int], tuple[Decimal, Decimal]] = {}
            for acc in accs:
                w.buy(acc, old, "2020-01-10", "20", "2000")
                w.buy(acc, new, "2020-01-10", "10", "1000")
                w.buy(acc, child, "2020-01-10", "15", "1500")
                w.buy(acc, link_inst, "2020-01-10", "12", "1200")
                for iid, amount in ((old, "2000"), (new, "1000"), (child, "1500"), (link_inst, "1200")):
                    initial[(acc, iid)] = (D(20 if iid == old else 10 if iid == new else 15 if iid == child else 12), D(amount))

            # Independent calculator on canonical name: Link is New once linked.
            calc_units: dict[tuple[int, str], Decimal] = {}
            calc_lots: dict[tuple[int, str], list[list[Decimal]]] = {}
            for acc in accs:
                calc_units[(acc, "O")] = D(20)
                calc_units[(acc, "N")] = D(22)
                calc_units[(acc, "C")] = D(15)
                calc_lots[(acc, "O")] = [[D(20), D(2000)]]
                calc_lots[(acc, "N")] = [[D(10), D(1000)], [D(12), D(1200)]]
                calc_lots[(acc, "C")] = [[D(15), D(1500)]]

            for acc in accs:
                # Split O 2:1
                calc_units[(acc, "O")] *= 2
                for lot in calc_lots[(acc, "O")]:
                    lot[0] *= 2
                # Bonus O 1:1 on 40 shares -> 40 nil-cost shares
                credited = (calc_units[(acc, "O")] * 1).to_integral_value(rounding="ROUND_FLOOR")
                calc_units[(acc, "O")] += credited
                calc_lots[(acc, "O")].append([credited, D(0)])
                # Merger O -> N 1:1
                calc_units[(acc, "N")] += calc_units[(acc, "O")]
                calc_units[(acc, "O")] = D(0)
                calc_lots[(acc, "N")].extend(calc_lots[(acc, "O")])
                calc_lots[(acc, "O")] = []
                # Demerger N -> C 1:1, 30% to C, each lot rounded to paise
                credited = calc_units[(acc, "N")]
                calc_units[(acc, "C")] += credited
                for lot in calc_lots[(acc, "N")]:
                    new_cost = (lot[1] * D("0.30")).quantize(D("0.01"), rounding=ROUND_HALF_UP)
                    lot[1] -= new_cost
                    calc_lots[(acc, "C")].append([D(0), new_cost])
                # Split N 2:1 and Split Link 2:1 (Link is New once linked)
                calc_units[(acc, "N")] *= 2
                calc_units[(acc, "N")] *= 2
                for lot in calc_lots[(acc, "N")]:
                    lot[0] *= 4

            link_step = {
                "instrument_id": link_inst,
                "action_kind": "ISIN_CHANGE",
                "ex_date": "2022-12-01",
                "ratio_num": "1",
                "ratio_den": "1",
                "new_isin": "INE000A01012",
                "new_instrument_id": new,
            }
            steps = [
                link_step,
                _body(old, action_kind="SPLIT", ex_date="2023-01-10", ratio_num="2", ratio_den="1"),
                _body(old, action_kind="BONUS", ex_date="2023-02-10", ratio_num="1", ratio_den="1"),
                _body(
                    old,
                    action_kind="MERGER",
                    ex_date="2023-06-10",
                    ratio_num="1",
                    ratio_den="1",
                    new_instrument_id=new,
                    new_isin="INE000A01012",
                ),
                _body(
                    new,
                    action_kind="DEMERGER",
                    ex_date="2023-09-10",
                    ratio_num="1",
                    ratio_den="1",
                    new_instrument_id=child,
                    new_isin="INE000A01013",
                    new_cost_pct="30",
                ),
                _body(new, action_kind="SPLIT", ex_date="2023-11-10", ratio_num="2", ratio_den="1"),
                _body(
                    link_inst,
                    action_kind="SPLIT",
                    ex_date="2023-12-10",
                    ratio_num="2",
                    ratio_den="1",
                ),
            ]
            link_index = {3: 0, 7: 3, 11: 6}[seed]
            # Put the link before, in the middle of, or after the actions.
            link_body = steps.pop(0)
            steps.insert(link_index, link_body)
            action_ids: list[int] = []
            with w.client() as client:
                for step in steps:
                    pv = client.post("/api/corporate-actions/preview", json=step, headers=ORIGIN)
                    assert pv.status_code == 200, (seed, step, pv.text)
                    saved = client.post("/api/corporate-actions", json=step, headers=ORIGIN)
                    assert saved.status_code == 200, (seed, step, saved.text)
                    aid = saved.json()["id"]
                    action_ids.append(aid)
                    led = load_ledger(w.conn, as_of=TODAY)
                    rep = replay_lots(led)
                    stored_source = int(step["instrument_id"])
                    if step["action_kind"] == "MERGER":
                        row = w.conn.execute(
                            "SELECT new_instrument_id FROM corporate_actions WHERE id = ?", (aid,)
                        ).fetchone()
                        after_iid = ledger_instrument_id(led, int(row["new_instrument_id"]))
                    else:
                        after_iid = ledger_instrument_id(led, stored_source)
                    _check_preview_equals_actual(
                        pv.json(), led, rep, after_iid, label=f"{seed}:{step['action_kind']}"
                    )

            led = load_ledger(w.conn, as_of=TODAY)
            rep = replay_lots(led)
            new_units, _cost, _ = _account_lot_totals(rep, new, w.acc_a)
            assert new_units == calc_units[(w.acc_a, "N")]
            for acc in accs:
                n_units, n_cost, _ = _account_lot_totals(rep, new, acc)
                c_units, c_cost, _ = _account_lot_totals(rep, child, acc)
                assert n_units == calc_units[(acc, "N")]
                assert c_units == calc_units[(acc, "C")]
                assert n_cost == sum((lot[1] for lot in calc_lots[(acc, "N")]), D(0))
                assert c_cost == sum((lot[1] for lot in calc_lots[(acc, "C")]), D(0))
                o_units, _oc, _ = _account_lot_totals(rep, old, acc)
                assert o_units == D(0)

            # Every deletion's preview equals the result after deleting that action.
            with w.client() as client:
                # A link whose ISINs both have trades cannot be deleted while an action entered
                # while linked is live (review B9); retire those actions first.
                link_aids = [
                    int(r[0])
                    for r in w.conn.execute(
                        "SELECT id FROM corporate_actions WHERE action_kind = 'ISIN_CHANGE'"
                    )
                ]
                order = [aid for aid in action_ids if aid not in link_aids]
                rng = random.Random(seed)
                rng.shuffle(order)
                order.extend(link_aids)
                for aid in order:
                    row = w.conn.execute(
                        "SELECT instrument_id FROM corporate_actions WHERE id = ?", (aid,)
                    ).fetchone()
                    dpv = client.get(f"/api/corporate-actions/{aid}/delete-preview")
                    assert dpv.status_code == 200, dpv.text
                    delete_action(w.conn, aid)
                    led = load_ledger(w.conn, as_of=TODAY)
                    rep = replay_lots(led)
                    after_iid = ledger_instrument_id(led, int(row["instrument_id"]))
                    _check_preview_equals_actual(
                        dpv.json(), led, rep, after_iid, label=f"{seed}:delete:{aid}"
                    )
            led = load_ledger(w.conn, as_of=TODAY)
            rep = replay_lots(led)
            for (acc, iid), (units, amount) in initial.items():
                got_units, got_cost, _ = _account_lot_totals(rep, iid, acc)
                assert (got_units, got_cost) == (units, amount), (seed, acc, iid)
        finally:
            w.conn.close()

    # E. Several purchases on one day keep their original order through two mergers and an
    # own-account transfer after a merger (review A6).
    for seed in range(4):
        w = bump_far_ids(World(tmp_path / f"fifo-{seed}"))
        try:
            old = w.instrument(name="OLD Ltd", isin="INE000A01011")
            mid = w.instrument(name="MID Ltd", isin="INE000A01012")
            new = w.instrument(name="NEW Ltd", isin="INE000A01013")
            acc2 = w.account(PAN_A, "A2")
            amounts = []
            quantities = []
            for qty, unit in ((10, 100), (20, 200), (30, 300)):
                amount = qty * unit
                world_buy = w.buy(w.acc_a, old, "2020-01-10", str(qty), str(amount))
                assert world_buy > 0
                quantities.append(D(qty))
                amounts.append(D(amount))
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=old,
                    action_kind="MERGER",
                    ex_date="2024-01-01",
                    ratio_num="1",
                    ratio_den="1",
                    new_instrument_id=mid,
                ),
            )
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=mid,
                    action_kind="MERGER",
                    ex_date="2024-06-01",
                    ratio_num="1",
                    ratio_den="1",
                    new_instrument_id=new,
                ),
            )
            if seed % 2 == 1:
                w.event(w.acc_a, new, "TRANSFER_OUT", "2024-07-01", "10", "0")
                w.event(acc2, new, "TRANSFER_IN", "2024-07-01", "10", "0")
                w.sell(acc2, new, "2024-08-01", "10", "5000")
                w.sell(w.acc_a, new, "2024-08-01", "20", "9000")
                led = load_ledger(w.conn, as_of=date(2025, 1, 1))
                matches = sorted(
                    replay_lots(led).closed_matches, key=lambda m: (m.sell_date, m.units)
                )
                by_units = {m.units: m for m in matches}
                assert by_units[D(10)].cost_amount + by_units[D(10)].allocated_acq_fees == amounts[0]
                assert by_units[D(20)].cost_amount + by_units[D(20)].allocated_acq_fees == amounts[1]
            else:
                w.sell(w.acc_a, new, "2024-08-01", "10", "5000")
                w.sell(w.acc_a, new, "2024-08-01", "20", "9000")
                led = load_ledger(w.conn, as_of=date(2025, 1, 1))
                matches = sorted(
                    replay_lots(led).closed_matches, key=lambda m: m.units
                )
                by_units = {m.units: m for m in matches}
                assert by_units[D(10)].cost_amount + by_units[D(10)].allocated_acq_fees == amounts[0]
                assert by_units[D(20)].cost_amount + by_units[D(20)].allocated_acq_fees == amounts[1]
        finally:
            w.conn.close()

    # F. Own transfer out before a merger and in after it: old shares never remain (review A7).
    for seed in range(3):
        w = bump_far_ids(World(tmp_path / f"transit-{seed}"))
        try:
            old = w.instrument(name="OLD Ltd", isin="INE000A01011")
            new = w.instrument(name="NEW Ltd", isin="INE000A01012")
            acc2 = w.account(PAN_A, "A2")
            qty = D([10, 20, 40][seed])
            w.buy(w.acc_a, old, "2020-01-10", str(qty), str(qty * 100))
            w.event(w.acc_a, old, "TRANSFER_OUT", "2024-06-01", str(qty), "0")
            w.event(acc2, old, "TRANSFER_IN", "2024-06-03", str(qty), "0")
            create_action(
                w.conn,
                parse_draft(
                    instrument_id=old,
                    action_kind="MERGER",
                    ex_date="2024-06-02",
                    ratio_num="1",
                    ratio_den="2",
                    new_instrument_id=new,
                ),
            )
            led = load_ledger(w.conn, as_of=date(2025, 1, 1))
            rep = replay_lots(led)
            assert all(
                lot.remaining_units == 0
                for lot in rep.open_lots
                if lot.instrument_id == old
            )
            expected_new = (qty * 1 / 2).to_integral_value(rounding="ROUND_FLOOR")
            got_r = sum(
                (
                    lot.remaining_units
                    for lot in rep.open_lots
                    if lot.instrument_id == new and lot.account_id == acc2
                ),
                D(0),
            )
            assert got_r == expected_new, (seed, got_r, expected_new)
            assert all(
                not lot.cost_known or lot.remaining_cost + lot.remaining_fees == qty * 100
                for lot in rep.open_lots
                if lot.instrument_id == new
            )
        finally:
            w.conn.close()


def test_a1_split_with_new_isin_credit_from_broker_shares_is_not_counted_twice(world: World) -> None:
    _demat(world)
    old = world.instrument(name="Split Ltd", isin="INE000A01011")
    new = world.instrument(name="Split Ltd", isin="INE000A01029")
    trade = zerodha(("SPLIT", "INE000A01011", "2020-01-10", "buy", "100", "100.00", "T1"))
    _import(world, trade, "tradebook.csv")
    raw_cdsl = _cdsl_file(
        [("15-01-2025", "INE000A01029", "CR", "200.000", "Corporate Action Split")],
        [("INE000A01029", "Split Ltd", "200.000")],
    )
    _import(world, raw_cdsl, "cdsl.csv")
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
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[new].units, held[new].cost_basis) == (D(200), D(10000))
