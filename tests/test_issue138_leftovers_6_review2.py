"""Second fix check of PR #172 (batch 6 of issue #138): links, mapped signs and stuck commit."""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import pytest

import ca_world
import test_issue40_column_mapping as t40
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


def _held(conn) -> dict[int, tuple[D, D]]:
    ledger = load_ledger(conn)
    return {
        h.instrument_id: (h.units, h.cost_basis)
        for h in compute_holdings(ledger, replay_lots(ledger))
    }


def _link(conn, old: int, new: int, *, day: str = "2022-01-01") -> int:
    new_row = conn.execute("SELECT isin FROM instruments WHERE id = ?", (new,)).fetchone()
    return create_action(
        conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date=day,
            new_isin=str(new_row["isin"]),
            new_instrument_id=new,
        ),
    )


def _split(conn, iid: int, *, day: str = "2024-01-01") -> int:
    return create_action(
        conn,
        parse_draft(
            instrument_id=iid,
            action_kind="SPLIT",
            ex_date=day,
            ratio_num="2",
            ratio_den="1",
        ),
    )


def test_reported_b9_only_new_has_trades_is_refused_while_split_seen(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, new, "2020-01-10", "10", "1000")
    link_id = _link(world.conn, old, new)
    split_id = _split(world.conn, old)
    before = list(world.conn.iterdump())
    with pytest.raises(CorporateActionError) as exc:
        delete_action(world.conn, link_id)
    assert str(split_id) in str(exc.value) or "split" in str(exc.value).lower()
    assert "first" in str(exc.value).lower()
    assert "entered again" in str(exc.value).lower()
    assert list(world.conn.iterdump()) == before
    with world.client() as client:
        pv = client.get(f"/api/corporate-actions/{link_id}/delete-preview")
        assert pv.status_code == 400
        assert str(split_id) in pv.text or "split" in pv.text.lower()
    delete_action(world.conn, split_id)
    delete_action(world.conn, link_id)
    assert _held(world.conn)[new] == (D("10"), D("1000"))
    world.conn.close()


def test_n1_demerger_into_linked_new_company_refuses_and_changes_nothing(
    tmp_path: Path,
) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    parent = world.instrument(name="Parent Ltd", isin="INE000A01013")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_a, parent, "2020-01-10", "100", "10000")
    link_id = _link(world.conn, old, new)
    dem_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="DEMERGER",
            ex_date="2023-01-01",
            ratio_num="1",
            ratio_den="10",
            new_instrument_id=new,
            retained_cost_pct="80",
        ),
    )
    held = _held(world.conn)
    assert held[new] == (D("20"), D("3000"))
    assert held[parent] == (D("100"), D("8000"))
    before = list(world.conn.iterdump())
    with pytest.raises(CorporateActionError) as exc:
        delete_action(world.conn, link_id)
    assert str(dem_id) in str(exc.value) or "demerger" in str(exc.value).lower()
    assert "first" in str(exc.value).lower() and "entered again" in str(exc.value).lower()
    assert list(world.conn.iterdump()) == before
    with world.client() as client:
        pv = client.get(f"/api/corporate-actions/{link_id}/delete-preview")
        assert pv.status_code == 400
        assert str(dem_id) in pv.text or "demerger" in pv.text.lower()

    delete_action(world.conn, dem_id)
    delete_action(world.conn, link_id)
    held = _held(world.conn)
    assert held[old] == (D("10"), D("1000"))
    assert held[parent] == (D("100"), D("10000"))
    assert new not in held or held[new][0] == 0
    # The link can be entered again afterwards.
    _link(world.conn, old, new, day="2022-02-01")
    assert _held(world.conn)[new] == (D("10"), D("1000"))
    world.conn.close()


def test_n1_merger_into_linked_new_company_refuses_and_changes_nothing(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    parent = world.instrument(name="Parent Ltd", isin="INE000A01013")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_a, parent, "2020-01-10", "100", "10000")
    link_id = _link(world.conn, old, new)
    merger_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="MERGER",
            ex_date="2023-01-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=new,
        ),
    )
    held = _held(world.conn)
    assert held[new] == (D("60"), D("11000"))
    assert parent not in held or held[parent][0] == 0
    before = list(world.conn.iterdump())
    with pytest.raises(CorporateActionError) as exc:
        delete_action(world.conn, link_id)
    assert str(merger_id) in str(exc.value) or "merger" in str(exc.value).lower()
    assert list(world.conn.iterdump()) == before
    delete_action(world.conn, merger_id)
    delete_action(world.conn, link_id)
    held = _held(world.conn)
    assert held[old] == (D("10"), D("1000"))
    assert held[parent] == (D("100"), D("10000"))
    assert new not in held or held[new][0] == 0
    world.conn.close()


def test_n2_split_after_demerger_into_linked_company_is_refused(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    parent = world.instrument(name="Parent Ltd", isin="INE000A01013")
    world.buy(world.acc_a, parent, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=parent,
            action_kind="DEMERGER",
            ex_date="2021-01-01",
            ratio_num="1",
            ratio_den="10",
            new_instrument_id=new,
            retained_cost_pct="80",
        ),
    )
    assert _held(world.conn)[new] == (D("10"), D("2000"))
    link_id = _link(world.conn, old, new)
    split_id = _split(world.conn, new)
    assert _held(world.conn)[new][0] == D("20")
    before = list(world.conn.iterdump())
    with pytest.raises(CorporateActionError) as exc:
        delete_action(world.conn, link_id)
    assert str(split_id) in str(exc.value) or "split" in str(exc.value).lower()
    assert list(world.conn.iterdump()) == before
    delete_action(world.conn, split_id)
    delete_action(world.conn, link_id)
    held = _held(world.conn)
    assert held[new] == (D("10"), D("2000"))
    assert held[parent] == (D("100"), D("8000"))
    world.conn.close()


def test_chain_of_links_blocks_deleting_either_link_while_action_is_live(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    middle = world.instrument(name="Middle Ltd", isin="INE000A01012")
    new = world.instrument(name="New Ltd", isin="INE000A01013")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_a, new, "2020-01-10", "5", "500")
    link1 = _link(world.conn, old, middle, day="2022-01-01")
    link2 = _link(world.conn, middle, new, day="2022-06-01")
    split_id = _split(world.conn, new)
    before = list(world.conn.iterdump())
    for link_id in (link1, link2):
        with pytest.raises(CorporateActionError) as exc:
            delete_action(world.conn, link_id)
        assert str(split_id) in str(exc.value) or "split" in str(exc.value).lower()
        assert list(world.conn.iterdump()) == before
    delete_action(world.conn, split_id)
    delete_action(world.conn, link2)
    delete_action(world.conn, link1)
    held = _held(world.conn)
    assert held[old] == (D("10"), D("1000"))
    assert held[new] == (D("5"), D("500"))
    world.conn.close()


def test_importer_made_action_after_link_also_blocks_unlink(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    link_id = _link(world.conn, old, new)
    with write_tx(world.conn):
        action_id = int(
            world.conn.execute(
                "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, "
                "ratio_den, detail, source, created_at) VALUES (?, 'SPLIT', '2024-01-01', '2', "
                "'1', '{}', 'nse_corporate', '2026-12-18T00:00:00+00:00')",
                (new,),
            ).lastrowid
        )
    before = list(world.conn.iterdump())
    with pytest.raises(CorporateActionError) as exc:
        delete_action(world.conn, link_id)
    assert str(action_id) in str(exc.value) or "split" in str(exc.value).lower()
    assert list(world.conn.iterdump()) == before
    world.conn.close()


def test_archive_restore_keeps_the_link_delete_rule(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path / "source")
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    link_id = _link(world.conn, old, new)
    split_id = _split(world.conn, new)
    archive = export_ledger_archive(world.conn)
    world.conn.close()

    dst_dir = tmp_path / "restored"
    cfg = Config.load(data_dir=dst_dir / "data", config_dir=dst_dir / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        prev = preview_import(conn, archive, "ledger.zip")
        commit_import(conn, cfg, prev, archive)
    finally:
        conn.close()

    restored = ca_world.World.__new__(ca_world.World)
    restored.cfg = cfg
    restored.conn = connect_rw(cfg.db_path)
    try:
        link_row = restored.conn.execute(
            "SELECT id FROM corporate_actions WHERE action_kind='ISIN_CHANGE' AND retired_at IS NULL"
        ).fetchone()
        split_row = restored.conn.execute(
            "SELECT id FROM corporate_actions WHERE action_kind='SPLIT' AND retired_at IS NULL"
        ).fetchone()
        assert int(link_row[0]) == link_id and int(split_row[0]) == split_id
        before = list(restored.conn.iterdump())
        with pytest.raises(CorporateActionError) as exc:
            delete_action(restored.conn, int(link_row[0]))
        assert str(split_id) in str(exc.value) or "split" in str(exc.value).lower()
        assert list(restored.conn.iterdump()) == before
        delete_action(restored.conn, int(split_row[0]))
        delete_action(restored.conn, int(link_row[0]))
        held = _held(restored.conn)
        assert held[old] == (D("10"), D("1000"))
    finally:
        restored.conn.close()


# --- N4: proven negative sales and price deciding the reading ---------------------------


def _n4_setup(tmp_path: Path):
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd")
    return cfg, conn


def test_n4_small_negative_sales_without_price_follow_main(tmp_path: Path) -> None:
    cfg, conn = _n4_setup(tmp_path)
    raw = (
        b"Date,Type,Ticker,Qty,Amount,Fees\n"
        b"10-Apr-2026,Buy,MADEUP,1,-5000,10\n"
        b"11-Apr-2026,Sell,MADEUP,1,-5,10\n"
        b"12-Apr-2026,Sell,MADEUP,1,-3,10\n"
    )
    plan = t40.plan_file(conn, raw, "small-neg.csv")
    mapping = t40.unique_mapping(
        plan, kind="shares_etf", account_name="Broker", amount_basis="after_charges"
    )
    prev = t40.preview_mapped(conn, raw, "small-neg.csv", mapping)
    assert [d.event.amount for d in prev.diff_events] == [D("4990.00"), D("5.00"), D("7.00")]
    conn.close()


def test_n4_price_column_decides_when_both_readings_are_possible(tmp_path: Path) -> None:
    cfg, conn = _n4_setup(tmp_path)
    raw = (
        b"Date,Type,Ticker,Qty,Price,Amount,Fees\n"
        b"11-Apr-2026,Sell,MADEUP,100,0.05,-10,15\n"
        b"12-Apr-2026,Sell,MADEUP,60,0.05,-12,15\n"
    )
    plan = t40.plan_file(conn, raw, "price-decides.csv")
    mapping = t40.unique_mapping(
        plan, kind="shares_etf", account_name="Broker", amount_basis="after_charges"
    )
    prev = t40.preview_mapped(conn, raw, "price-decides.csv", mapping)
    assert [d.event.amount for d in prev.diff_events] == [D("5.00"), D("3.00")]
    # A proven negative-sales file still lets the price pick the reading that matches it.
    raw2 = (
        b"Date,Type,Ticker,Qty,Price,Amount,Fees\n"
        b"13-Apr-2026,Sell,MADEUP,1,25,-15,10\n"
        b"14-Apr-2026,Sell,MADEUP,1,5,-10,15\n"
    )
    plan2 = t40.plan_file(conn, raw2, "price-decides-proven.csv")
    mapping2 = t40.unique_mapping(
        plan2, kind="shares_etf", account_name="Broker", amount_basis="after_charges"
    )
    prev2 = t40.preview_mapped(conn, raw2, "price-decides-proven.csv", mapping2)
    assert [d.event.amount for d in prev2.diff_events] == [D("25.00"), D("5.00")]
    conn.close()


def test_negative_convention_still_needs_a_proof_sale(tmp_path: Path) -> None:
    cfg, conn = _n4_setup(tmp_path)
    raw = (
        b"Date,Type,Ticker,Qty,Amount,Fees\n"
        b"10-Apr-2026,Sell,MADEUP,4,-10390,10\n"
        b"11-Apr-2026,Sell,MADEUP,1,-5,10\n"
    )
    plan = t40.plan_file(conn, raw, "proof.csv")
    mapping = t40.unique_mapping(
        plan, kind="shares_etf", account_name="Broker", amount_basis="after_charges"
    )
    prev = t40.preview_mapped(conn, raw, "proof.csv", mapping)
    assert [d.event.amount for d in prev.diff_events] == [D("10400.00"), D("15.00")]
    conn.close()


@pytest.mark.parametrize(("kind", "old_cost"), [("DEMERGER", "3000"), ("MERGER", "11000")])
def test_editing_an_action_entered_before_the_link_keeps_its_own_new_company(
    tmp_path: Path, kind: str, old_cost: str
) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    parent = world.instrument(name="Parent Ltd", isin="INE000A01037")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_a, new, "2020-01-10", "5", "500")
    world.buy(world.acc_a, parent, "2020-01-10", "100", "10000")
    body = {"ex_date": "2021-01-01", "ratio_num": "1", "ratio_den": "10"}
    if kind == "DEMERGER":
        body["retained_cost_pct"] = "80"
    action_id = create_action(
        world.conn,
        parse_draft(instrument_id=parent, action_kind=kind, new_instrument_id=old, **body),
    )
    link_id = _link(world.conn, old, new)
    edit = {**body, "ratio_den": "5", "new_isin": "INE000A01011", "new_name": "Old Ltd"}
    with world.client() as client:
        client.headers["origin"] = "https://localhost"
        preview = client.post(
            "/api/corporate-actions/preview",
            json={**edit, "instrument_id": parent, "action_kind": kind, "replaces_id": action_id},
        )
        assert preview.status_code == 200, preview.text
        saved = client.put(f"/api/corporate-actions/{action_id}", json=edit)
        assert saved.status_code == 200, saved.text
    delete_action(world.conn, link_id)
    # 100 / 5 = 20 shares go to Old Ltd, on top of its own 10; New Ltd keeps its 5.
    held = _held(world.conn)
    assert held[old] == (D("30"), D(old_cost))
    assert held[new] == (D("5"), D("500"))
    names = dict(world.conn.execute("SELECT id, name FROM instruments").fetchall())
    assert (names[old], names[new]) == ("Old Ltd", "New Ltd")
    world.conn.close()


def test_changing_the_new_company_of_an_action_never_renames_the_other_company(
    tmp_path: Path,
) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    other = world.instrument(name="Other Ltd", isin="INE000A01029")
    parent = world.instrument(name="Parent Ltd", isin="INE000A01037")
    world.buy(world.acc_a, parent, "2020-01-10", "100", "10000")
    body = {"ex_date": "2021-01-01", "ratio_num": "1", "ratio_den": "10"}
    action_id = create_action(
        world.conn,
        parse_draft(instrument_id=parent, action_kind="MERGER", new_instrument_id=old, **body),
    )
    with world.client() as client:
        client.headers["origin"] = "https://localhost"
        saved = client.put(
            f"/api/corporate-actions/{action_id}",
            json={**body, "new_isin": "INE000A01029", "new_name": "Old Ltd"},
        )
        assert saved.status_code == 200, saved.text
    assert _held(world.conn)[other][0] == D("10")
    names = dict(world.conn.execute("SELECT id, name FROM instruments").fetchall())
    assert (names[old], names[other]) == ("Old Ltd", "Other Ltd")
    world.conn.close()
