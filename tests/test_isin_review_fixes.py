# ruff: noqa: B023
"""Regression tests for the two reviews of PR #149 (issue #26).

All names, PANs and figures are made up. Every expected figure is hand-worked.
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ca_world import PAN_A, World
from chavanni.core import clock
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.returns import (
    portfolio_cashflows,
    portfolio_totals,
    returns_left_out,
    xirr_for_instrument,
)
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.nse_bhavcopy import sync_nse_bhavcopy
from chavanni.core.ingest.models import IngestionError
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
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.tax.gains import export_schedule_112a_csv, realized_gains
from test_import_undo_shared_rows import cdsl

TODAY = date(2026, 12, 10)
ORIGIN = {"Origin": "https://localhost"}
D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


@pytest.fixture
def world(tmp_path: Path):
    w = World(tmp_path)
    yield w
    w.conn.close()


def _quotes(conn, rows):
    """Insert simple events in one transaction. (acc, inst, type, date, qty, amount, detail)."""
    with write_tx(conn):
        for i, row in enumerate(rows):
            acc, inst, etype, day, qty, amount, *rest = row
            detail = rest[0] if rest else {}
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                    fees, source_kind, dedup_key, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, '0', ?, '0', 'manual', ?, ?, '2026-01-01')
                """,
                (etype, acc, inst, day, qty, amount, f"q{i}", json.dumps(detail)),
            )


def _holdings(conn, as_of: date = TODAY):
    led = load_ledger(conn, as_of=as_of)
    rep = replay_lots(led)
    return led, rep, compute_holdings(led, rep)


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


def _buy_csv(rows: list[tuple[str, str, str, str, str, str]], pan: str = PAN_A) -> bytes:
    head = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,institution\n"
    out = [head]
    for acc, isin, ticker, name, day, qty in rows:
        amount = Decimal(qty) * Decimal(100)
        out.append(
            f"{acc},{pan},equity,{isin},{ticker},{name},BUY,{day},{qty},100,{amount},0,Example Broking\n"
        )
    return "".join(out).encode()


def _demat(world: World, pan: str, ext: str) -> int:
    return world.account(pan, ext)


# ---------------------------------------------------------------------------------------
# Review A findings
# ---------------------------------------------------------------------------------------


def test_new_company_split_or_bonus_before_merger_never_touches_merged_shares(world: World) -> None:
    n = world.instrument(name="New Ltd", isin="INE000A01010")
    o = world.instrument(name="Old Ltd", isin="INE000A01011")
    world.buy(world.acc_a, n, "2021-01-10", "10", "1000")
    world.buy(world.acc_a, o, "2022-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=n,
            action_kind="SPLIT",
            ex_date="2023-06-01",
            ratio_num="5",
            ratio_den="1",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=o,
            action_kind="MERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=n,
        ),
    )
    (h,) = compute_holdings(load_ledger(world.conn))
    assert h.units == D(150)  # 10 N split 5:1 = 50, plus 100 O merged after the split
    assert h.cost_basis == D(11000)


def test_new_company_bonus_before_merger_never_touches_merged_shares(world: World) -> None:
    n = world.instrument(name="New Ltd", isin="INE000A01010")
    o = world.instrument(name="Old Ltd", isin="INE000A01011")
    world.buy(world.acc_a, n, "2021-01-10", "10", "1000")
    world.buy(world.acc_a, o, "2022-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=n,
            action_kind="BONUS",
            ex_date="2022-06-01",
            ratio_num="1",
            ratio_den="1",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=o,
            action_kind="MERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=n,
        ),
    )
    (h,) = compute_holdings(load_ledger(world.conn))
    assert h.units == D(120)  # 10+10 bonus N = 20, plus 100 O
    assert h.cost_basis == D(11000)


def test_demerger_splits_the_2018_value_once_by_the_same_share_as_cost(world: World) -> None:
    p = world.instrument(name="Parent Ltd", isin="INE000A01011")
    c = world.instrument(name="Child Ltd", isin="INE000A01012")
    world.buy(world.acc_a, p, "2015-01-10", "100", "10000")
    with write_tx(world.conn):
        world.conn.execute(
            "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, '500', 'user')",
            (p,),
        )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=c,
            new_cost_pct="20",
        ),
    )
    world.sell(world.acc_a, c, "2025-06-01", "100", "12000")
    world.sell(world.acc_a, p, "2025-06-01", "100", "45000")
    gains = realized_gains(load_ledger(world.conn, as_of=date(2026, 1, 1)), "2025-26", PAN_A)
    by_name = {r.instrument_name: r for r in gains.rows}
    assert by_name["Child Ltd"].gain == D("2000.00")
    assert by_name["Parent Ltd"].gain == D("5000.00")
    assert by_name["Child Ltd"].fmv_2018_total == D("10000.00")
    assert by_name["Parent Ltd"].fmv_2018_total == D("40000.00")
    assert "not verified" in (by_name["Child Ltd"].rule_note or "").lower()


def test_circle_between_companies_is_refused_save_preview_and_archive(world: World) -> None:
    p = world.instrument(name="Parent Ltd", isin="INE000A01011")
    c = world.instrument(name="Child Ltd", isin="INE000A01012")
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
            new_cost_pct="20",
        ),
    )
    body = {
        "instrument_id": c,
        "action_kind": "MERGER",
        "ex_date": "2025-01-01",
        "ratio_num": "1",
        "ratio_den": "2",
        "new_instrument_id": p,
    }
    before = world.conn.execute("SELECT count(*) FROM corporate_actions").fetchone()[0]
    with world.client() as client:
        r = client.post("/api/corporate-actions", json=body, headers=ORIGIN)
        assert r.status_code == 400 and "circle" in r.json()["detail"].lower()
        pv = client.post("/api/corporate-actions/preview", json=body, headers=ORIGIN)
        assert pv.status_code == 400 and "circle" in pv.json()["detail"].lower()
    assert world.conn.execute("SELECT count(*) FROM corporate_actions").fetchone()[0] == before
    with pytest.raises(CorporateActionError):
        create_action(
            world.conn,
            parse_draft(
                instrument_id=c,
                action_kind="MERGER",
                ex_date="2025-01-01",
                ratio_num="1",
                ratio_den="2",
                new_instrument_id=p,
            ),
        )


def test_circle_damaged_directly_keeps_shares_and_marks_both_unknown(world: World) -> None:
    p = world.instrument(name="Parent Ltd", isin="INE000A01011")
    c = world.instrument(name="Child Ltd", isin="INE000A01012")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    world.buy(world.acc_a, c, "2021-01-10", "10", "500")
    with write_tx(world.conn):
        world.conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, detail, source, created_at, new_instrument_id) "
            "VALUES (?, 'DEMERGER', '2024-01-01', '1', '1', '{\"new_cost_pct\":\"20\"}', 'manual', '2026-01-01', ?)",
            (p, c),
        )
        world.conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, detail, source, created_at, new_instrument_id) "
            "VALUES (?, 'MERGER', '2025-01-01', '1', '2', '{}', 'manual', '2026-01-01', ?)",
            (c, p),
        )
    led, _rep, holdings = _holdings(world.conn)
    by_id = {h.instrument_id: h for h in holdings}
    assert p in by_id and c in by_id
    assert by_id[p].cost_basis is None and by_id[c].cost_basis is None
    assert "circle" in (by_id[p].quality_note or "").lower()
    assert "circle" in (by_id[c].quality_note or "").lower()


def test_own_transfer_between_demats_after_merger_is_not_the_action_credit(world: World) -> None:
    acc2 = _demat(world, PAN_A, "A2")
    o = world.instrument(name="Old Ltd", isin="INE000A01011")
    n = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, o, "2020-01-10", "10", "1000")
    world.buy(acc2, o, "2020-01-10", "10", "3000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=o,
            action_kind="MERGER",
            ex_date="2026-10-25",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=n,
        ),
    )
    _quotes(
        world.conn,
        [
            (acc2, n, "TRANSFER_OUT", "2026-11-23", "10", "0", {"cdsl_depository_txn": True}),
            (world.acc_a, n, "TRANSFER_IN", "2026-11-23", "10", "0", {"cdsl_depository_txn": True}),
        ],
    )
    (h,) = compute_holdings(load_ledger(world.conn, as_of=date(2026, 12, 10)))
    assert (h.instrument_id, h.units, h.cost_basis) == (n, D(20), D(4000))


def test_fifo_of_merged_lots_uses_the_effective_date_after_other_transfers(world: World) -> None:
    acc2 = _demat(world, PAN_A, "A2")
    n = world.instrument(name="New Ltd", isin="INE000A01010")
    o = world.instrument(name="Old Ltd", isin="INE000A01011")
    world.buy(world.acc_a, n, "2021-01-10", "10", "1000")
    world.buy(world.acc_a, o, "2020-01-10", "10", "5000")
    world.buy(acc2, n, "2022-01-10", "10", "2000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=o,
            action_kind="MERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=n,
        ),
    )
    _quotes(
        world.conn,
        [
            (acc2, n, "TRANSFER_OUT", "2024-05-10", "10", "0", {}),
            (world.acc_a, n, "TRANSFER_IN", "2024-05-10", "10", "0", {}),
        ],
    )
    world.sell(world.acc_a, n, "2025-06-01", "10", "10000")
    gain = realized_gains(load_ledger(world.conn, as_of=TODAY), "2025-26", PAN_A)
    (row,) = gain.rows
    assert row.acq_date == date(2021, 1, 10)
    assert row.actual_cost == D("1000.00") and row.gain == D("9000.00")


def test_bonus_stripping_still_applies_after_a_merger(world: World) -> None:
    o = world.instrument(name="Old Ltd", isin="INE000A01011")
    n = world.instrument(name="New Ltd", isin="INE000A01012")
    world.buy(world.acc_a, o, "2025-06-10", "100", "20000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=o,
            action_kind="BONUS",
            ex_date="2025-07-01",
            record_date="2025-07-01",
            ratio_num="1",
            ratio_den="1",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=o,
            action_kind="MERGER",
            ex_date="2025-09-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=n,
        ),
    )
    world.sell(world.acc_a, n, "2025-12-01", "100", "10000")
    led = load_ledger(world.conn, as_of=date(2026, 1, 1))
    rep = replay_lots(led)
    gains = realized_gains(led, "2025-26", PAN_A, replay=rep)
    (row,) = gains.rows
    assert row.gain == D("0.00")
    assert row.bonus_stripping_loss_ignored == D("10000.00")
    assert "not verified" in (row.rule_note or "").lower()
    bonus_lot = next(lot for lot in rep.open_lots if lot.instrument_id == n)
    assert bonus_lot.bonus_stripping_adjustment == D("10000.00")
    assert bonus_lot.remaining_cost == D("10000.00")


def test_switch_in_merger_never_guesses_an_old_fund_by_date(world: World) -> None:
    share = world.instrument(name="Listed Ltd", isin="INE000A01011")
    new = world.instrument("mutual_fund", "New Fund", "INF000A01012")
    world.buy(world.acc_a, share, "2019-05-01", "100", "10000")
    world.price(share, "500", on="2026-12-09")
    world.event(
        world.acc_a,
        new,
        "SWITCH_IN_MERGER",
        "2025-06-15",
        "200",
        "800",
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2019-05-01",
            "description": "Scheme merger allotment",
        },
    )
    world.price(new, "10", on="2026-12-09")
    led = load_ledger(world.conn, as_of=TODAY)
    left = returns_left_out(led, pan=PAN_A)
    assert "corporate_action_side" not in left.reasons.get(share, ())
    assert share not in left.reasons
    share_xirr = xirr_for_instrument(led, share, pan=PAN_A, current_value=D("50000"))
    assert share_xirr.rate_pct is not None
    assert "corporate_action_side" not in left.reasons.get(new, ())
    cfs = sorted(portfolio_cashflows(led, pan=PAN_A, instrument_id=new, current_value=D(0)))
    assert (date(2019, 5, 1), D("-800")) in cfs


def test_switch_in_merger_with_other_funds_leaves_only_the_merged_holding_unknown(
    world: World,
) -> None:
    old = world.instrument("mutual_fund", "Old Fund", "INF000A01011")
    other = world.instrument("mutual_fund", "Other Fund", "INF000A01012")
    new = world.instrument("mutual_fund", "New Fund", "INF000A01013")
    world.event(world.acc_a, old, "SWITCH_OUT_MERGER", "2019-05-01", "100", "800")
    world.buy(world.acc_a, other, "2019-05-01", "10", "500")
    world.event(
        world.acc_a,
        new,
        "SWITCH_IN_MERGER",
        "2019-05-03",
        "200",
        "800",
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2019-05-01",
            "description": "Scheme merger allotment",
        },
    )
    led = load_ledger(world.conn, as_of=TODAY)
    left = returns_left_out(led, pan=PAN_A)
    assert "corporate_action_side" in left.reasons.get(new, ())
    assert "corporate_action_side" not in left.reasons.get(old, ())
    assert "corporate_action_side" not in left.reasons.get(other, ())
    totals = portfolio_totals(led, compute_holdings(led, pan=PAN_A), pan=PAN_A)
    assert totals.xirr.rate_pct is None


# ---------------------------------------------------------------------------------------
# Review B findings
# ---------------------------------------------------------------------------------------


def test_link_chain_and_unlink_restore_exact_instruments_after_imports_and_undo(
    world: World,
) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    third = world.instrument(name="Third Ltd", isin="INE000A01037")
    for isin, ticker, name, day, qty in (
        ("INE000A01011", "OLD", "Old Ltd", "2020-01-10", "10"),
        ("INE000A01029", "NEW", "New Ltd", "2022-01-10", "5"),
        ("INE000A01037", "THIRD", "Third Ltd", "2024-01-10", "2"),
    ):
        _import(world, _buy_csv([("A1", isin, ticker, name, day, qty)]), f"{ticker.lower()}.csv")
    a1 = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2021-06-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    a2 = create_action(
        world.conn,
        parse_draft(
            instrument_id=new,
            action_kind="ISIN_CHANGE",
            ex_date="2023-06-01",
            new_isin="INE000A01037",
            new_instrument_id=third,
        ),
    )
    (h,) = compute_holdings(load_ledger(world.conn))
    assert (h.units, h.cost_basis) == (D(17), D(1700))
    delete_action(world.conn, a2)
    by_name = {h.name: (h.units, h.cost_basis) for h in compute_holdings(load_ledger(world.conn))}
    assert by_name == {"New Ltd": (D(15), D(1500)), "Third Ltd": (D(2), D(200))}
    delete_action(world.conn, a1)
    by_name = {h.name: (h.units, h.cost_basis) for h in compute_holdings(load_ledger(world.conn))}
    assert by_name == {"Old Ltd": (D(10), D(1000)), "New Ltd": (D(5), D(500)), "Third Ltd": (D(2), D(200))}

    # Import an old-ISIN file while linked, then undo and re-import both files, then unlink.
    a1 = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2021-06-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    res_old, _ = _import(
        world, _buy_csv([("A1", "INE000A01011", "OLD", "Old Ltd", "2025-01-10", "3")]), "old-more.csv"
    )
    res_new, _ = _import(
        world, _buy_csv([("A1", "INE000A01029", "NEW", "New Ltd", "2025-02-10", "2")]), "new-more.csv"
    )
    assert sum(h.units for h in compute_holdings(load_ledger(world.conn))) == D(22)
    reverse_import(world.conn, res_old.import_file_id)
    reverse_import(world.conn, res_new.import_file_id)
    _import(world, _buy_csv([("A1", "INE000A01011", "OLD", "Old Ltd", "2025-01-10", "3")]), "old-more.csv")
    _import(world, _buy_csv([("A1", "INE000A01029", "NEW", "New Ltd", "2025-02-10", "2")]), "new-more.csv")
    delete_action(world.conn, a1)
    by_name = {h.name: (h.units, h.cost_basis) for h in compute_holdings(load_ledger(world.conn))}
    assert by_name["Old Ltd"][0] == D(13)
    assert by_name["New Ltd"][0] == D(7)
    assert by_name["Third Ltd"][0] == D(2)


def test_link_import_stores_on_the_old_instrument_and_del_unlink_restores(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_a, new, "2022-01-10", "5", "1000")
    a = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2021-06-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    res, _ = _import(
        world, _buy_csv([("A1", "INE000A01011", "OLD", "Old Ltd", "2025-01-10", "3")]), "old-extra.csv"
    )
    row = world.conn.execute(
        "SELECT instrument_id FROM ledger_events WHERE import_file_id = ?", (res.import_file_id,)
    ).fetchone()
    assert row["instrument_id"] == old
    (h,) = compute_holdings(load_ledger(world.conn))
    assert h.units == D(18)
    delete_action(world.conn, a)
    by_name = {h.name: (h.units, h.cost_basis) for h in compute_holdings(load_ledger(world.conn))}
    assert by_name == {"Old Ltd": (D(13), D(1300)), "New Ltd": (D(5), D(1000))}


def test_undone_statement_does_not_come_back_on_unlink(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_a, new, "2022-01-10", "5", "1000")
    # A committed CAS snapshot for old that is undone before deleting the link.
    with write_tx(world.conn):
        file_id = int(
            world.conn.execute(
                "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status) "
                "VALUES ('snap-old', 'old.pdf', 'test', 'cas_cdsl', '2026-01-01T00:00:00+00:00', 'committed')"
            ).lastrowid
        )
        world.conn.execute(
            "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, reported_value, source_kind) "
            "VALUES (?, ?, ?, '2023-01-01', '13', NULL, 'cas_cdsl')",
            (file_id, world.acc_a, old),
        )
    a = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2021-06-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    delete_action(world.conn, a)
    # The snapshot still belongs to the old instrument and no moved rows exist.
    snap = world.conn.execute("SELECT instrument_id, reported_units FROM statement_snapshots").fetchone()
    assert (snap["instrument_id"], D(snap["reported_units"])) == (old, D(13))
    led, _rep, holdings = _holdings(world.conn)
    assert {h.instrument_id: h.units for h in holdings} == {old: D(10), new: D(5)}


def test_split_with_new_isin_and_cdsl_rows_give_200_in_every_order_and_after_undo(
    world: World,
) -> None:
    from itertools import permutations

    from test_import_undo_shared_rows import BO, PAN

    def make_world(suffix: str) -> World:
        w = World(world.cfg.data_dir.parent / suffix)
        w.instrument(name="Split Ltd", isin="INE000A01011")
        w.instrument(name="Split Ltd", isin="INE000A01029")
        _import(
            w,
            _buy_csv([("A1", "INE000A01011", "SPLIT", "Split Ltd", "2020-01-10", "100")]),
            "buy.csv",
        )
        return w

    file_raw = cdsl(
        [
            ("15-01-2025", "INE000A01011", "DR", "100.000", "Corporate Action Split"),
            ("15-01-2025", "INE000A01029", "CR", "200.000", "Corporate Action Split"),
        ],
        [("INE000A01029", "Split Ltd", "200.000")],
    ).replace(BO.encode(), b"A1").replace(PAN.encode(), PAN_A.encode())
    for idx, order in enumerate(permutations(("a", "l", "f"))):
        w = make_world(f"b2-{idx}")
        try:
            old = w.conn.execute(
                "SELECT id FROM instruments WHERE isin = 'INE000A01011'"
            ).fetchone()["id"]
            new = w.conn.execute(
                "SELECT id FROM instruments WHERE isin = 'INE000A01029'"
            ).fetchone()["id"]
            action_draft = parse_draft(
                instrument_id=old,
                action_kind="SPLIT",
                ex_date="2025-01-01",
                ratio_num="2",
                ratio_den="1",
            )
            link_draft = parse_draft(
                instrument_id=old,
                action_kind="ISIN_CHANGE",
                ex_date="2025-01-01",
                new_isin="INE000A01029",
                new_instrument_id=new,
            )
            res = None
            for step in order:
                if step == "a":
                    create_action(w.conn, action_draft)
                elif step == "l":
                    create_action(w.conn, link_draft)
                else:
                    res, _ = _import(w, file_raw, "split-cdsl.csv")
            led, rep, (h,) = _holdings(w.conn, as_of=date(2026, 1, 1))
            assert (h.instrument_id, h.units, h.cost_basis) == (new, D(200), D(10000)), order
            rows = [r for r in compute_reconcile(led) if r.instrument_id == new]
            assert not rows or all(r.status == "match" for r in rows), (order, rows)
            assert res is not None
            reverse_import(w.conn, res.import_file_id)
            (h2,) = compute_holdings(load_ledger(w.conn, as_of=date(2026, 1, 1)))
            assert (h2.units, h2.cost_basis) == (D(200), D(10000)), order
        finally:
            w.conn.close()


def test_demerged_child_can_get_its_own_split_merger_and_preview(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    child = world.instrument(name="Child Ltd", isin="INE000A01012")
    third = world.instrument(name="Third Ltd", isin="INE000A01013")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=child,
            new_cost_pct="20",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=child,
            action_kind="SPLIT",
            ex_date="2025-01-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    by_id = {h.instrument_id: (h.units, h.cost_basis) for h in compute_holdings(load_ledger(world.conn))}
    assert by_id[old] == (D(100), D("8000.00"))
    assert by_id[child] == (D(200), D("2000.00"))
    with world.client() as client:
        pv = client.post(
            "/api/corporate-actions/preview",
            json={
                "instrument_id": child,
                "action_kind": "MERGER",
                "ex_date": "2026-01-01",
                "ratio_num": "1",
                "ratio_den": "1",
                "new_instrument_id": third,
                "new_isin": "INE000A01013",
            },
            headers=ORIGIN,
        )
        assert pv.status_code == 200, pv.text
        body = pv.json()
        assert body["units_before"] == "200" and body["units_after"] == "200"


def test_preview_shows_both_companies_and_refuses_what_saving_refuses(world: World) -> None:
    inst = world.instrument(name="Old Ltd", isin="INE000A01011")
    world.buy(world.acc_a, inst, "2020-01-10", "1200", "120000")
    with world.client() as client:
        p = client.post(
            "/api/corporate-actions/preview",
            json={
                "instrument_id": inst,
                "action_kind": "MERGER",
                "ex_date": "2024-01-01",
                "ratio_num": "1",
                "ratio_den": "2",
                "new_isin": "INE000A01029",
                "new_name": "New Ltd",
            },
            headers=ORIGIN,
        )
        assert p.status_code == 200, p.text
        body = p.json()
        assert (body["units_before"], body["units_after"]) == ("1200", "600")
        assert body["accounts"][0]["avg_cost_after"] == "200.00"
        roles = {c["role"]: c for c in body["companies"]}
        assert roles["old"]["units_after"] == "0"
        assert roles["new"]["name"] == "New Ltd" and roles["new"]["units_after"] == "600"
        d = client.post(
            "/api/corporate-actions/preview",
            json={
                "instrument_id": inst,
                "action_kind": "DEMERGER",
                "ex_date": "2024-01-01",
                "ratio_num": "1",
                "ratio_den": "1",
                "new_isin": "INE000A01029",
                "new_name": "New Ltd",
                "new_cost_pct": "30",
            },
            headers=ORIGIN,
        )
        assert d.status_code == 200, d.text
        db = d.json()
        assert not any("not named" in w or "missing" in w for w in db["warnings"])
        droles = {c["role"]: c for c in db["companies"]}
        assert droles["old"]["units_after"] == "1200" and droles["old"]["avg_cost_after"] == "70.00"
        assert droles["new"]["units_after"] == "1200" and droles["new"]["avg_cost_after"] == "30.00"
        # Link to an existing share shows both companies and its other units.
        new = world.instrument(name="New Existing Ltd", isin="INE000A01039")
        world.buy(world.acc_a, new, "2022-01-10", "300", "60000")
        link = client.post(
            "/api/corporate-actions/preview",
            json={
                "instrument_id": new,
                "action_kind": "ISIN_CHANGE",
                "ex_date": "2024-01-01",
                "new_isin": "INE000A01011",
                "new_instrument_id": inst,
            },
            headers=ORIGIN,
        )
        assert link.status_code == 200, link.text
        lb = link.json()
        assert "INE000A01039" in lb["description"] and "INE000A01011" in lb["description"]
        assert lb["units_before"] == "1500" and lb["units_after"] == "1500"
        # Preview refuses the same unknown target id saving refuses.
        bad = client.post(
            "/api/corporate-actions/preview",
            json={
                "instrument_id": inst,
                "action_kind": "MERGER",
                "ex_date": "2024-01-01",
                "ratio_num": "1",
                "ratio_den": "1",
                "new_instrument_id": 99999,
            },
            headers=ORIGIN,
        )
        assert bad.status_code == 404


def test_data_health_suggestion_through_real_bhavcopy_feed(world: World) -> None:
    old = world.instrument(name="Alpha Ltd", isin="INE000A01011")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.price(old, "100", on="2026-11-30")
    with write_tx(world.conn):
        world.conn.execute("UPDATE instruments SET ticker = 'ALPHA' WHERE id = ?", (old,))
    header = "TradDt,TckrSymb,SctySrs,ISIN,ClsPric,PrvsClsgPric\n"
    for day in ("2026-12-01", "2026-12-02", "2026-12-08", "2026-12-09"):
        csv_text = header + f"{day},ALPHA,EQ,INE000A01029,110,100\n"
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr(f"BhavCopy_{day}.csv", csv_text)
        sync_nse_bhavcopy(
            world.conn,
            as_of=date.fromisoformat(day),
            zip_bytes=zbuf.getvalue(),
            gap_fill_days=0,
        )
    new = world.conn.execute("SELECT id FROM instruments WHERE isin = 'INE000A01029'").fetchone()["id"]
    assert world.conn.execute(
        "SELECT count(*) FROM prices WHERE instrument_id = ?", (new,)
    ).fetchone()[0] == 0
    led = load_ledger(world.conn, as_of=date(2026, 12, 20))
    health = build_data_health(led, world.conn, world.cfg, today=date(2026, 12, 20))
    items = [it for it in health["items"] if it["code"] == "isin_link_suggestion"]
    assert len(items) == 1
    from urllib.parse import parse_qs, urlsplit

    qs = parse_qs(urlsplit(items[0]["link_path"]).query)
    assert qs["isin_link_on"][0] == "2026-12-01"
    assert int(qs["isin_link_new_id"][0]) == new


def test_archive_refuses_damaged_links_self_target_and_action_circles(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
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
    parent = world.instrument(name="Parent Ltd", isin="INE000A01013")
    child = world.instrument(name="Child Ltd", isin="INE000A01014")
    world.buy(world.acc_a, parent, "2020-01-10", "10", "1000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="DEMERGER",
            ex_date="2025-01-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=child,
            new_cost_pct="40",
        ),
    )
    archive = export_ledger_archive(world.conn)

    def damaged(filename: str, edit) -> bytes:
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

    # 1. moved_rows is not empty
    def moved(rows):
        col = rows[0].index("moved_rows")
        rows[1][col] = '{"prices": [{}]}'

    # 2. a link from an instrument to itself
    def self_link(rows):
        col = rows[0].index("new_instrument_id")
        old_col = rows[0].index("old_instrument_id")
        rows[1][col] = rows[1][old_col]

    # 3. demerger whose new company is itself
    def self_demerger(rows):
        inst_col = rows[0].index("instrument_id")
        kind_col = rows[0].index("action_kind")
        for row in rows[1:]:
            if row[kind_col] == "DEMERGER":
                row[rows[0].index("new_instrument_id")] = row[inst_col]

    # 4. two mergers pointing at each other
    def merger_circle(rows):
        kind_col = rows[0].index("action_kind")
        inst_col = rows[0].index("instrument_id")
        template = list(rows[1])
        for i, (src, dst) in enumerate(((parent, child), (child, parent)), start=10):
            row = list(template)
            row[0] = str(i)
            row[inst_col] = str(src)
            row[kind_col] = "MERGER"
            row[rows[0].index("new_instrument_id")] = str(dst)
            rows.append(row)

    for filename, edit in (
        ("instrument_links.csv", moved),
        ("instrument_links.csv", self_link),
        ("corporate_actions.csv", self_demerger),
        ("corporate_actions.csv", merger_circle),
    ):
        bad = damaged(filename, edit)
        with pytest.raises(IngestionError):
            preview_import(world.conn, bad, "damaged.zip")


def test_two_demergers_of_one_share_on_a_day_are_accepted(world: World) -> None:
    p = world.instrument(name="Parent Ltd", isin="INE000A01011")
    c1 = world.instrument(name="Child One Ltd", isin="INE000A01012")
    c2 = world.instrument(name="Child Two Ltd", isin="INE000A01013")
    world.buy(world.acc_a, p, "2020-01-10", "10", "1000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=c1,
            new_cost_pct="20",
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="5",
            new_instrument_id=c2,
            new_cost_pct="10",
        ),
    )
    by_id = {h.instrument_id: (h.units, h.cost_basis) for h in compute_holdings(load_ledger(world.conn))}
    assert by_id[p] == (D(10), D("700.00"))
    assert by_id[c1] == (D(5), D("200.00"))
    assert by_id[c2] == (D(2), D("100.00"))


def test_112a_csv_lists_a_sale_under_the_isin_on_the_sale_date(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2025-09-01",
            new_isin="INE000A01029",
        ),
    )
    world.sell(world.acc_a, old, "2025-06-01", "10", "2000")
    world.sell(world.acc_a, old, "2025-12-01", "10", "2000")
    gains = realized_gains(load_ledger(world.conn, as_of=TODAY), "2025-26", PAN_A)
    csv_text = export_schedule_112a_csv(gains)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    by_date = {r["Sale Date"]: r["ISIN Code"] for r in rows}
    assert by_date["2025-06-01"] == "INE000A01011"
    assert by_date["2025-12-01"] == "INE000A01029"


def test_link_refused_when_one_statement_lists_both_shares_on_one_date(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_a, new, "2020-01-10", "5", "500")
    with write_tx(world.conn):
        fid = int(
            world.conn.execute(
                "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status) "
                "VALUES ('cas-both', 'cas-both.pdf', 'test', 'cas_cdsl', '2026-01-01T00:00:00+00:00', 'committed')"
            ).lastrowid
        )
        for inst, units in ((old, "10"), (new, "5")):
            world.conn.execute(
                "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, reported_value, source_kind) "
                "VALUES (?, ?, ?, '2026-03-31', ?, NULL, 'cas_cdsl')",
                (fid, world.acc_a, inst, units),
            )
    with world.client() as client:
        r = client.post(
            "/api/corporate-actions",
            json={
                "instrument_id": old,
                "action_kind": "ISIN_CHANGE",
                "ex_date": "2021-01-01",
                "new_isin": "INE000A01029",
                "new_instrument_id": new,
            },
            headers=ORIGIN,
        )
        assert r.status_code == 400
        assert "cas-both.pdf" in r.json()["detail"]


def test_random_corporate_actions_match_a_small_independent_calculator(world: World) -> None:
    """Random splits, bonuses, merger and demerger on three accounts, against a calculator."""
    import random
    from collections import defaultdict
    from decimal import ROUND_HALF_UP

    def split_part(total: Decimal, fraction: Decimal) -> Decimal:
        if total <= 0 or fraction <= 0:
            return Decimal("0")
        if fraction >= 1:
            return total
        return min(total, (total * fraction).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    for seed in range(8):
        rng = random.Random(seed)
        w2 = World(world.cfg.data_dir.parent / f"prop-{seed}")
        try:
            accs = [w2.acc_a, w2.account(PAN_A, "A2")]
            broker = int(
                w2.conn.execute(
                    "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                    "VALUES ('broker', 'Example Broking', 'B1', ?, '2026-01-01')",
                    (PAN_A,),
                ).lastrowid
            )
            accs.append(broker)
            inst = {
                name: w2.instrument(name=f"{name} Ltd", isin=isin)
                for name, isin in (
                    ("New", "INE000A01010"),
                    ("Old", "INE000A01011"),
                    ("Child", "INE000A01012"),
                    ("Link", "INE000A01013"),
                )
            }
            units: dict[tuple[int, str], Decimal] = defaultdict(lambda: Decimal("0"))
            lots: dict[tuple[int, str], list[tuple[Decimal, date]]] = defaultdict(list)
            initial: dict[tuple[int, str], tuple[Decimal, Decimal]] = {}
            for name, iid in inst.items():
                for acc in accs:
                    for j in range(2):
                        day = date(2018 + j, 1 + (seed + j) % 12, 10)
                        qty = Decimal(rng.randint(5, 40))
                        amount = qty * Decimal(rng.randint(50, 300))
                        w2.event(acc, iid, "BUY", day.isoformat(), str(qty), str(amount))
                        units[(acc, name)] += qty
                        lots[(acc, name)].append((amount, day))
            for key, value in units.items():
                initial[key] = (
                    value,
                    sum((c for c, _d in lots[key]), Decimal("0")),
                )
            link_id: int | None = None
            if rng.random() < 0.5:
                link_id = create_action(
                    w2.conn,
                    parse_draft(
                        instrument_id=inst["Link"],
                        action_kind="ISIN_CHANGE",
                        ex_date=date(2022, 12, 1).isoformat(),
                        new_isin="INE000A01010",
                        new_instrument_id=inst["New"],
                    ),
                )
                # Following a link resolves both rows as the surviving New company's history.
                for acc in accs:
                    units[(acc, "New")] += units[(acc, "Link")]
                    lots[(acc, "New")].extend(lots[(acc, "Link")])
                    units[(acc, "Link")] = Decimal("0")
                    lots[(acc, "Link")] = []

            def add_action(
                name: str, kind: str, ex: date, num: str, den: str, **kw: Any
            ) -> Any:
                return parse_draft(
                    instrument_id=inst[name],
                    action_kind=kind,
                    ex_date=ex.isoformat(),
                    ratio_num=num,
                    ratio_den=den,
                    **kw,
                )

            def apply_split(name: str, num: Decimal, den: Decimal) -> None:  # noqa: B023
                factor = num / den
                for acc in accs:
                    units[(acc, name)] *= factor

            def apply_bonus(name: str, num: Decimal, den: Decimal, ex: date) -> None:  # noqa: B023
                for acc in accs:
                    held = units[(acc, name)]
                    credited = (held * num / den).to_integral_value(rounding="ROUND_FLOOR")
                    if credited > 0:
                        units[(acc, name)] += credited
                        lots[(acc, name)].append((Decimal("0"), ex))

            def apply_merger(src: str, dst: str, num: Decimal, den: Decimal) -> None:  # noqa: B023
                for acc in accs:
                    held = units[(acc, src)]
                    credited = (held * num / den).to_integral_value(rounding="ROUND_FLOOR")
                    if credited > 0:
                        units[(acc, dst)] += credited
                        lots[(acc, dst)].extend(lots[(acc, src)])
                    units[(acc, src)] = Decimal("0")
                    lots[(acc, src)] = []

            def apply_demerger(  # noqa: B023
                src: str, dst: str, num: Decimal, den: Decimal, new_pct: Decimal
            ) -> None:
                fraction = new_pct / Decimal("100")
                for acc in accs:
                    held = units[(acc, src)]
                    credited = (held * num / den).to_integral_value(rounding="ROUND_FLOOR")
                    if credited <= 0:
                        continue
                    units[(acc, dst)] += credited
                    new_src_lots: list[tuple[Decimal, date]] = []
                    for cost, acq in lots[(acc, src)]:
                        new_cost = split_part(cost, fraction)
                        new_src_lots.append((cost - new_cost, acq))
                        lots[(acc, dst)].append((new_cost, acq))
                    lots[(acc, src)] = new_src_lots

            scheduled: list[tuple[date, int, str, Any]] = []
            action_ids: list[int] = []
            if rng.random() < 0.7:
                num, den = rng.choice([("2", "1"), ("1", "2"), ("3", "2")])
                d = add_action("Old", "SPLIT", date(2023, 2, 1), num, den)
                scheduled.append((d.ex_date, 0, "split", ("Old", Decimal(num), Decimal(den))))
                action_ids.append(create_action(w2.conn, d))
            if rng.random() < 0.6:
                num, den = rng.choice([("1", "2"), ("2", "1"), ("3", "1")])
                d = add_action("New", "SPLIT", date(2023, 3, 1), num, den)
                scheduled.append((d.ex_date, 1, "split", ("New", Decimal(num), Decimal(den))))
                action_ids.append(create_action(w2.conn, d))
            if rng.random() < 0.6:
                num, den = rng.choice([("1", "1"), ("1", "2")])
                d = add_action("Old", "BONUS", date(2023, 5, 1), num, den)
                scheduled.append((d.ex_date, 2, "bonus", ("Old", Decimal(num), Decimal(den), d.ex_date)))
                action_ids.append(create_action(w2.conn, d))
            m_num, m_den = rng.choice([("1", "1"), ("2", "1"), ("1", "2")])
            md = add_action(
                "Old", "MERGER", date(2024, 1, 1), m_num, m_den, new_instrument_id=inst["New"]
            )
            scheduled.append((md.ex_date, 3, "merger", ("Old", "New", Decimal(m_num), Decimal(m_den))))
            action_ids.append(create_action(w2.conn, md))
            if rng.random() < 0.6:
                num, den = rng.choice([("1", "1"), ("1", "2")])
                d = add_action("New", "BONUS", date(2024, 3, 1), num, den)
                scheduled.append((d.ex_date, 4, "bonus", ("New", Decimal(num), Decimal(den), d.ex_date)))
                action_ids.append(create_action(w2.conn, d))
            d_num, d_den = rng.choice([("1", "1"), ("2", "1"), ("1", "2")])
            pct = rng.choice([20, 30, 40, 60, 75])
            dd = add_action(
                "New",
                "DEMERGER",
                date(2024, 6, 1),
                d_num,
                d_den,
                new_instrument_id=inst["Child"],
                new_cost_pct=str(pct),
            )
            scheduled.append(
                (
                    dd.ex_date,
                    5,
                    "demerger",
                    ("New", "Child", Decimal(d_num), Decimal(d_den), Decimal(str(pct))),
                )
            )
            action_ids.append(create_action(w2.conn, dd))
            if rng.random() < 0.6:
                num, den = rng.choice([("2", "1"), ("3", "1"), ("1", "2")])
                d = add_action("New", "SPLIT", date(2024, 9, 1), num, den)
                scheduled.append((d.ex_date, 6, "split", ("New", Decimal(num), Decimal(den))))
                action_ids.append(create_action(w2.conn, d))
            if rng.random() < 0.5:
                num, den = rng.choice([("2", "1"), ("1", "2")])
                d = add_action("Child", "SPLIT", date(2024, 10, 1), num, den)
                scheduled.append((d.ex_date, 7, "split", ("Child", Decimal(num), Decimal(den))))
                action_ids.append(create_action(w2.conn, d))

            for _day, _rank, kind, args in sorted(scheduled, key=lambda x: (x[0], x[1])):
                if kind == "split":
                    apply_split(*args)
                elif kind == "bonus":
                    apply_bonus(*args)
                elif kind == "merger":
                    apply_merger(*args)
                elif kind == "demerger":
                    apply_demerger(*args)

            led, rep, _holdings_list = _holdings(w2.conn)
            actual_units = {
                (aid, name): value
                for (aid, iid), value in rep.units_by_acc_inst.items()
                if (name := next((n for n, x in inst.items() if x == iid), None)) is not None
            }
            for name in inst:
                for acc in accs:
                    assert actual_units.get((acc, name), Decimal("0")) == units[(acc, name)], (
                        seed,
                        name,
                        acc,
                    )
            for name in inst:
                for acc in accs:
                    actual_cost = sum(
                        (
                            lot.cost_with_fees
                            for lot in rep.open_lots
                            if lot.instrument_id == inst[name]
                            and lot.account_id == acc
                            and lot.remaining_units > 0
                        ),
                        Decimal("0"),
                    )
                    expected_cost = sum((c for c, _d in lots[(acc, name)] if c), Decimal("0"))
                    assert actual_cost == expected_cost, (seed, name, acc, actual_cost, expected_cost)

            # An action entered while linked stays until the link's actions are deleted if both
            # ISINs have trades (review B9); delete the link after those actions.
            deletion_order = list(action_ids)
            rng.shuffle(deletion_order)
            if link_id is not None:
                deletion_order.append(link_id)
            for aid in deletion_order:
                delete_action(w2.conn, aid)
            _led2, rep2, _ = _holdings(w2.conn)
            restored = dict(rep2.units_by_acc_inst)
            for name in inst:
                for acc in accs:
                    assert restored.get((acc, inst[name]), Decimal("0")) == initial[(acc, name)][0]
                    cost = sum(
                        (
                            lot.cost_with_fees
                            for lot in rep2.open_lots
                            if lot.instrument_id == inst[name] and lot.account_id == acc
                        ),
                        Decimal("0"),
                    )
                    assert cost == initial[(acc, name)][1]
        finally:
            w2.conn.close()


def test_statement_credit_exact_units_76_days_later_is_the_action_not_a_second_holding(
    world: World,
) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="3",
            ratio_den="4",
            new_instrument_id=new,
            new_cost_pct="20",
        ),
    )
    # 100 old -> 75 whole new shares. The credit arrives 76 days after the ex-date.
    raw = _buy_csv([("A1", "INE000A01012", "NEW", "New Ltd", "2024-03-17", "75")])
    # A zero-value statement credit row, not a priced purchase.
    raw = raw.replace(b",75,100,7500,0,", b",75,0,0,0,")
    _import(world, raw, "late-credit.csv")
    (h_new,) = [h for h in compute_holdings(load_ledger(world.conn)) if h.instrument_id == new]
    assert h_new.units == D(75)
    assert h_new.cost_basis == D("2000.00")


def test_statement_units_that_do_not_fit_the_action_say_cant_compare(world: World) -> None:
    old = world.instrument(name="Split Ltd", isin="INE000A01011")
    new = world.instrument(name="Split Ltd", isin="INE000A01029")
    from ca_world import PAN_B
    from test_import_undo_shared_rows import BO

    world.account(PAN_B, BO)
    raw_buy = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,institution\n"
        f"{BO},{PAN_B},equity,INE000A01011,SPLIT,Split Ltd,BUY,2020-01-10,100,100,10000,0,Example Broking\n"
    ).encode()
    _import(world, raw_buy, "buy-bo.csv", pan=PAN_B)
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
    raw = cdsl(
        [
            ("15-01-2025", "INE000A01011", "DR", "100.000", "Corporate Action Split"),
            ("15-01-2025", "INE000A01029", "CR", "150.000", "Corporate Action Split"),
        ],
        [("INE000A01029", "Split Ltd", "150.000")],
    )
    _import(world, raw, "wrong-units.csv", pan=PAN_B)
    led, rep, (h,) = _holdings(world.conn)
    assert (h.instrument_id, h.units, h.cost_basis) == (new, D(200), D(10000))
    rows = [r for r in compute_reconcile(led) if r.instrument_id == new]
    assert rows and rows[0].status == "can't compare"
    assert "200" in (rows[0].note or "") and "150" in (rows[0].note or "")


