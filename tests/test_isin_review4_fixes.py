"""Fixes for the second fix check (review D: archive, kinds, demerger history, same-day actions)."""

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

from ca_world import PAN_A, World, bump_far_ids
from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.corporate_actions import (
    CorporateActionError,
    create_action,
    delete_action,
    parse_draft,
)
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger_export import export_ledger_archive
from test_isin_review3_fixes import _cdsl, _demat, _holdings, _import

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


def _empty_cfg(tmp_path: Path, name: str) -> Config:
    cfg = Config.load(data_dir=tmp_path / name / "data", config_dir=tmp_path / name / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg


def _roundtrip(world: World, tmp_path: Path) -> None:
    archive = export_ledger_archive(world.conn)
    dst = _empty_cfg(tmp_path, f"import-{len(list(tmp_path.iterdir()))}")
    conn = connect_rw(dst.db_path)
    try:
        prev = preview_import(conn, archive, "ledger.zip")
        commit_import(conn, dst, prev, archive)
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------
# Review D 1: malformed ordinary ISINs never stop export / re-import
# ---------------------------------------------------------------------------------------


def test_d1_archive_exports_and_imports_malformed_ordinary_isins(world: World, tmp_path: Path) -> None:
    with world.client() as client:
        for idx, isin in enumerate(("UNLISTED1", "ABC", "INE040A0103")):
            buy = client.post(
                "/api/manual-events",
                json={
                    "pan": PAN_A,
                    "kind": "equity",
                    "isin": isin,
                    "name": f"Malformed {idx}",
                    "event_type": "BUY",
                    "trade_date": f"2025-0{idx + 1}-10",
                    "quantity": "100",
                    "price": "100",
                    "amount": "10000",
                },
                headers=ORIGIN,
            )
            assert buy.status_code == 200, buy.text
            iid = buy.json()["instrument_id"]
            div = client.post(
                "/api/manual-events",
                json={
                    "pan": PAN_A,
                    "kind": "equity",
                    "isin": isin,
                    "name": f"Malformed {idx}",
                    "event_type": "DIVIDEND",
                    "trade_date": "2025-06-10",
                    "quantity": "1",
                    "price": "0",
                    "amount": "100",
                },
                headers=ORIGIN,
            )
            assert div.status_code == 200, div.text
            split = client.post(
                "/api/corporate-actions",
                json={
                    "instrument_id": iid,
                    "action_kind": "SPLIT",
                    "ex_date": "2025-07-01",
                    "ratio_num": "2",
                    "ratio_den": "1",
                },
                headers=ORIGIN,
            )
            assert split.status_code == 200, split.text
        # A link from a malformed old ISIN to a valid new ISIN is accepted by the form and archive.
        old = world.conn.execute("SELECT id FROM instruments WHERE isin = 'ABC'").fetchone()["id"]
        link = client.post(
            "/api/corporate-actions",
            json={
                "instrument_id": old,
                "action_kind": "ISIN_CHANGE",
                "ex_date": "2025-08-01",
                "new_isin": "INE000A01099",
            },
            headers=ORIGIN,
        )
        assert link.status_code == 200, link.text
    archive = export_ledger_archive(world.conn)
    assert archive
    _roundtrip(world, tmp_path)


# ---------------------------------------------------------------------------------------
# Review D 2: effective kind in one helper; archive ignores retired action kinds
# ---------------------------------------------------------------------------------------


def test_d2_effective_kind_link_and_merger_export_and_import(world: World, tmp_path: Path) -> None:
    # Stored as equity and etf, both fund ISINs: effective kind is etf for both.
    old = world.instrument(name="Fund Units", isin="INF000A01011")
    new = world.instrument("etf", "Fund Units", "INF000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    link_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-01-01",
            new_isin="INF000A01029",
            new_instrument_id=new,
        ),
    )
    delete_action(world.conn, link_id)
    merger_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2025-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
        ),
    )
    # The retired action's stored kinds differ, but it is not a live joined action.
    _roundtrip(world, tmp_path)
    # Linking them while live (with the old merger now retired) exports and imports too.
    delete_action(world.conn, merger_id)
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-02-01",
            new_isin="INF000A01029",
            new_instrument_id=new,
        ),
    )
    _roundtrip(world, tmp_path)


# ---------------------------------------------------------------------------------------
# Review D 3: split after link on a share created only through a demerger
# ---------------------------------------------------------------------------------------


def test_d3_split_after_link_of_a_demerged_share_is_accepted(world: World) -> None:
    p = world.instrument(name="Parent Ltd", isin="INE000A01011")
    c = world.instrument(name="Child Ltd", isin="INE000A01029")
    a = world.instrument(name="After Ltd", isin="INE000A01037")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="2",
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
    create_action(
        world.conn,
        parse_draft(
            instrument_id=a,
            action_kind="SPLIT",
            ex_date="2025-01-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert held[a].units == D(100)


# ---------------------------------------------------------------------------------------
# Review D 4: two actions on one day run in dependency order; preview reads replay
# ---------------------------------------------------------------------------------------


def test_d4_demerger_then_merger_same_day_moves_shares_and_preview_matches(world: World) -> None:
    p = world.instrument(name="Parent Ltd", isin="INE000A01011")
    c = world.instrument(name="Child Ltd", isin="INE000A01029")
    a = world.instrument(name="After Ltd", isin="INE000A01037")
    world.buy(world.acc_a, p, "2020-01-10", "100", "100000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="DEMERGER",
            ex_date="2025-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=c,
            new_cost_pct="40",
        ),
    )
    with world.client() as client:
        pv = client.post(
            "/api/corporate-actions/preview",
            json={
                "instrument_id": c,
                "action_kind": "MERGER",
                "ex_date": "2025-01-01",
                "ratio_num": "1",
                "ratio_den": "1",
                "new_instrument_id": a,
                "new_isin": "INE000A01037",
            },
            headers=ORIGIN,
        )
        assert pv.status_code == 200, pv.text
        body = pv.json()
        roles = {x["role"]: x for x in body.get("companies", [])}
        assert roles["old"]["units_after"] == "0"
        assert roles["new"]["units_after"] == "100"
        assert roles["new"]["avg_cost_after"] == "400.00"
        saved = client.post(
            "/api/corporate-actions",
            json={
                "instrument_id": c,
                "action_kind": "MERGER",
                "ex_date": "2025-01-01",
                "ratio_num": "1",
                "ratio_den": "1",
                "new_instrument_id": a,
                "new_isin": "INE000A01037",
            },
            headers=ORIGIN,
        )
        assert saved.status_code == 200, saved.text
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[a].units, held[a].cost_basis) == (D(100), D(40000))
    assert c not in held or held[c].units == 0
    assert (held[p].units, held[p].cost_basis) == (D(100), D(60000))


def test_d4_merger_chain_same_day_moves_shares(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    a = world.instrument(name="A Ltd", isin="INE000A01037")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="MERGER",
            ex_date="2025-01-01",
            ratio_num="2",
            ratio_den="1",
            new_instrument_id=c,
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=c,
            action_kind="MERGER",
            ex_date="2025-01-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=a,
        ),
    )
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[a].units, held[a].cost_basis) == (D(100), D(10000))
    assert c not in held or held[c].units == 0


# ---------------------------------------------------------------------------------------
# Review D 5: editing from either side, same-day two companies into one, demerger link,
# Remove holding refusal
# ---------------------------------------------------------------------------------------


def test_d5_edit_merger_same_date_from_either_company_page(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    acc2 = world.account(PAN_A, "A2")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    world.buy(acc2, old, "2020-01-10", "100", "20000")
    aid = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=new,
        ),
    )
    with world.client() as client:
        detail = client.get(f"/api/holdings/{new}").json()
        act = next(a for a in detail["corporate_actions"] if a["id"] == aid)
        assert act["new_isin"] == "INE000A01029"
        assert act["new_name"] == "New Ltd"
        for instrument_id in (old, new):
            pv = client.post(
                "/api/corporate-actions/preview",
                json={
                    "instrument_id": instrument_id,
                    "action_kind": "MERGER",
                    "ex_date": "2024-01-01",
                    "ratio_num": "1",
                    "ratio_den": "1",
                    "new_instrument_id": new,
                    "new_isin": "INE000A01029",
                    "replaces_id": aid,
                },
                headers=ORIGIN,
            )
            assert pv.status_code == 200, (instrument_id, pv.text)
        up = client.put(
            f"/api/corporate-actions/{aid}",
            json={
                "ex_date": "2024-01-01",
                "ratio_num": "1",
                "ratio_den": "1",
                "new_instrument_id": new,
                "new_isin": "INE000A01029",
            },
            headers=ORIGIN,
        )
        assert up.status_code == 200, up.text
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[new].units, held[new].cost_basis) == (D(200), D(30000))


def test_d5_edit_demerger_same_date_from_either_company_page(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    aid = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
            new_cost_pct="40",
        ),
    )
    with world.client() as client:
        detail = client.get(f"/api/holdings/{new}").json()
        act = next(a for a in detail["corporate_actions"] if a["id"] == aid)
        assert act["instrument_id"] == old
        assert act["new_isin"] == "INE000A01029"
        assert act["new_name"] == "New Ltd"
        assert act["new_cost_pct"] == "40"
        for instrument_id in (old, new):
            pv = client.post(
                "/api/corporate-actions/preview",
                json={
                    "instrument_id": instrument_id,
                    "action_kind": "DEMERGER",
                    "ex_date": "2024-01-01",
                    "ratio_num": "1",
                    "ratio_den": "1",
                    "new_instrument_id": new,
                    "new_isin": "INE000A01029",
                    "new_cost_pct": "50",
                    "replaces_id": aid,
                },
                headers=ORIGIN,
            )
            assert pv.status_code == 200, (instrument_id, pv.text)
        up = client.put(
            f"/api/corporate-actions/{aid}",
            json={
                "ex_date": "2024-01-01",
                "ratio_num": "1",
                "ratio_den": "1",
                "new_instrument_id": new,
                "new_isin": "INE000A01029",
                "new_cost_pct": "50",
            },
            headers=ORIGIN,
        )
        assert up.status_code == 200, up.text
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[old].units, held[old].cost_basis) == (D(100), D(5000))
    assert (held[new].units, held[new].cost_basis) == (D(100), D(5000))

def test_d5_two_companies_merge_into_one_same_day(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    a = world.instrument(name="A Ltd", isin="INE000A01037")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    world.buy(world.acc_a, c, "2020-01-10", "50", "5000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="MERGER",
            ex_date="2025-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=a,
        ),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=c,
            action_kind="MERGER",
            ex_date="2025-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=a,
        ),
    )
    _, _, held = _holdings(world, as_of=date(2026, 1, 1))
    assert (held[a].units, held[a].cost_basis) == (D(150), D(15000))


def test_d5_two_demerger_share_link_not_wrongly_refused(world: World) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c1 = world.instrument(name="C1 Ltd", isin="INE000A01029")
    c2 = world.instrument(name="C2 Ltd", isin="INE000A01037")
    a = world.instrument(name="A Ltd", isin="INE000A01040")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    for child in (c1, c2):
        create_action(
            world.conn,
            parse_draft(
                instrument_id=p,
                action_kind="DEMERGER",
                ex_date="2024-01-01",
                ratio_num="1",
                ratio_den="1",
                new_instrument_id=child,
                new_cost_pct="10",
            ),
        )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="ISIN_CHANGE",
            ex_date="2024-06-01",
            new_isin="INE000A01040",
            new_instrument_id=a,
        ),
    )


def test_d5_remove_holding_that_exists_only_through_merger_is_refused(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="MERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=new,
        ),
    )
    with world.client() as client:
        r = client.post(
            f"/api/instruments/{new}/remove",
            json={"pan": None, "ignore_future_imports": True, "clear_snapshots": True},
            headers=ORIGIN,
        )
        assert r.status_code == 400, r.text
        assert "delete the merger first" in r.text.lower()
    _, _, held = _holdings(world)
    assert held[new].units == D(100)


# ---------------------------------------------------------------------------------------
# Review D 5: CDSL rows under both ISINs of a linked share ask separately and Skip works
# ---------------------------------------------------------------------------------------


def test_d5_linked_isins_cdsl_rows_ask_each_and_skip_works(world: World) -> None:
    ext = "1208160011111111"
    _demat(world, ext)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-01-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    raw = _cdsl(
        ext,
        [
            ("10-06-2024", "INE000A01011", "CR", "100.000", "Off-Market transfer gift"),
            ("11-06-2024", "INE000A01029", "CR", "50.000", "Off-Market transfer gift"),
        ],
        [("INE000A01029", "New Ltd", "150.000")],
    )
    probe = preview_import(world.conn, raw, "linked-cdsl.csv")
    confirms = {u.account_key: PAN_A for u in probe.unconfirmed_accounts}
    prev = preview_import(world.conn, raw, "linked-cdsl.csv", pan_confirmations=confirms)
    groups = [g for g in prev.depository_groups if g.needs_answer]
    assert len(groups) >= 2
    res = commit_import(
        world.conn,
        world.cfg,
        prev,
        raw,
        depository_answers={g.group_key: "skip" for g in groups},
        pan_confirmations=confirms,
    )
    assert res.import_file_id > 0
    _, _, held = _holdings(world)
    assert held[new].units == D(100)
