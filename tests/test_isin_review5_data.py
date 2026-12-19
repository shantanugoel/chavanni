"""Fixes for the third data review of PR #149 (issue #26: archive, kinds and earlier actions).

All names, PANs and figures are made up.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ca_world import PAN_A, World, bump_far_ids
from chavanni.core import clock
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.amfi import sync_amfi_nav
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.corporate_actions import (
    CorporateActionError,
    create_action,
    delete_action,
    edit_action,
    parse_draft,
)
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.isin_history import resolve_isin_id
from chavanni.core.ledger_export import export_ledger_archive
from test_import_undo_shared_rows import zerodha
from test_isin_review3_fixes import _cdsl, _demat
from test_isin_review4_fixes import _roundtrip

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


def _import_cdsl(w: World, raw: bytes, name: str = "cdsl.csv"):
    probe = preview_import(w.conn, raw, name)
    confirms = {u.account_key: PAN_A for u in probe.unconfirmed_accounts}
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


def _preview_import(w: World, raw: bytes, name: str = "cdsl.csv"):
    probe = preview_import(w.conn, raw, name)
    confirms = {u.account_key: PAN_A for u in probe.unconfirmed_accounts}
    return preview_import(w.conn, raw, name, pan_confirmations=confirms), confirms


def _holdings(w: World, as_of: date = TODAY):
    led = load_ledger(w.conn, as_of=as_of)
    rep = replay_lots(led)
    return led, rep, {h.instrument_id: h for h in compute_holdings(led, rep)}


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


def _export_ok(world: World, tmp_path: Path, label: str) -> None:
    del label
    export_ledger_archive(world.conn)
    _roundtrip(world, tmp_path)


# ---------------------------------------------------------------------------------------
# Review 1a: ISIN change, then AMFI sync (effective kind changes), export still works
# ---------------------------------------------------------------------------------------


def test_review5_1a_isin_change_then_amfi_sync_exports_and_roundtrips(
    world: World, tmp_path: Path
) -> None:
    ext = "1208160011111111"
    _demat(world, ext)
    raw = _cdsl(
        ext,
        [("10-06-2024", "INF000A01011", "CR", "100.000", "Market Purchase")],
        [("INF000A01011", "Gamma Nifty Index Fund", "100.000")],
    )
    _import_cdsl(world, raw)
    old = int(world.conn.execute("SELECT id FROM instruments WHERE isin = 'INF000A01011'").fetchone()["id"])
    assert world.conn.execute("SELECT kind FROM instruments WHERE id = ?", (old,)).fetchone()["kind"] == "mutual_fund"
    link_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-07-01",
            new_isin="INF000A01029",
        ),
    )
    new = resolve_isin_id(world.conn, "INF000A01029")
    assert new is not None and new != old
    amfi = (
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;"
        "Net Asset Value;Date\n\n"
        "Open Ended Schemes(Other Scheme - Other ETFs)\n\nTest Mutual Fund\n"
        "900301;INF000A01029;-;Gamma Nifty ETF - Direct Plan - Growth;Direct;Growth;10.0000;17-Dec-2026\n"
    )
    sync_amfi_nav(world.conn, raw_text=amfi)
    old_kind = world.conn.execute("SELECT kind, category FROM instruments WHERE id = ?", (old,)).fetchone()
    new_row = world.conn.execute("SELECT kind, category, sub_category FROM instruments WHERE id = ?", (new,)).fetchone()
    assert old_kind["kind"] == "mutual_fund" and old_kind["category"] is None
    assert new_row["kind"] == "mutual_fund"
    assert new_row["category"] == "Other Scheme" and new_row["sub_category"] == "Other ETFs"
    _export_ok(world, tmp_path, "after-sync")
    delete_action(world.conn, link_id)
    _export_ok(world, tmp_path, "after-delete")
    # Linking again after the sync is accepted (stored kinds still match) and exports too.
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-07-01",
            new_isin="INF000A01029",
        ),
    )
    _export_ok(world, tmp_path, "after-relink")


# ---------------------------------------------------------------------------------------
# Review 1b: INF->INE or INE->INF ISIN change is refused as a likely typo
# ---------------------------------------------------------------------------------------


def test_review5_1b_wrong_isin_prefix_is_refused_with_typo_message(world: World) -> None:
    fund = world.instrument("equity", "Nifty Units", "INF204KB14I2")
    world.buy(world.acc_a, fund, "2020-01-10", "100", "10000")
    with world.client() as client:
        r = client.post(
            "/api/corporate-actions",
            json=_body(
                fund,
                action_kind="ISIN_CHANGE",
                ex_date="2024-01-01",
                new_isin="INE204KB14I2",
            ),
            headers=ORIGIN,
        )
        assert r.status_code == 400, r.text
        detail = r.json()["detail"].lower()
        assert "typo" in detail and ("ine" in detail or "inf" in detail)
        pv = client.post(
            "/api/corporate-actions/preview",
            json=_body(
                fund,
                action_kind="ISIN_CHANGE",
                ex_date="2024-01-01",
                new_isin="INE204KB14I2",
            ),
            headers=ORIGIN,
        )
        assert pv.status_code == 400, pv.text
    assert world.conn.execute("SELECT count(*) FROM corporate_actions WHERE retired_at IS NULL").fetchone()[0] == 0
    share = world.instrument("equity", "Alpha Ltd", "INE000A01011")
    world.buy(world.acc_a, share, "2020-01-10", "100", "10000")
    with world.client() as client:
        r = client.post(
            "/api/corporate-actions",
            json=_body(
                share,
                action_kind="ISIN_CHANGE",
                ex_date="2024-01-01",
                new_isin="INF000A01029",
            ),
            headers=ORIGIN,
        )
        assert r.status_code == 400, r.text
        detail = r.json()["detail"].lower()
        assert "typo" in detail and ("ine" in detail or "inf" in detail)


def test_review5_1b_archive_still_exports_a_legacy_wrong_prefix_link(
    world: World, tmp_path: Path
) -> None:
    old = world.instrument("equity", "Nifty Units", "INF204KB14I2")
    new = world.instrument("equity", "Nifty Units", "INE204KB14I2")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    with write_tx(world.conn):
        aid = int(
            world.conn.execute(
                """
                INSERT INTO corporate_actions (
                    instrument_id, action_kind, ex_date, ratio_num, ratio_den, detail, source,
                    created_at, new_instrument_id
                ) VALUES (?, 'ISIN_CHANGE', '2024-01-01', '1', '1', ?, 'manual', '2026-01-01', ?)
                """,
                (old, '{"new_isin":"INE204KB14I2"}', new),
            ).lastrowid
        )
        world.conn.execute(
            """
            INSERT INTO instrument_links (
                old_instrument_id, new_instrument_id, action_id, old_isin, new_isin, changed_on,
                source, created_at, undone_at, moved_rows
            ) VALUES (?, ?, ?, 'INF204KB14I2', 'INE204KB14I2', '2024-01-01', 'manual',
                      '2026-01-01', NULL, '{}')
            """,
            (old, new, aid),
        )
    _export_ok(world, tmp_path, "legacy-wrong-prefix")


# ---------------------------------------------------------------------------------------
# Review 1c: merger/demerger into an unknown ISIN copies the source kind and prefix check
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("action_kind", ["MERGER", "DEMERGER"])
def test_review5_1c_unknown_isin_merger_and_demerger_get_source_kind_and_export(
    world: World, tmp_path: Path, action_kind: str
) -> None:
    source = world.instrument("mutual_fund", "Gamma Nifty ETF", "INF000A01011")
    world.buy(world.acc_a, source, "2020-01-10", "100", "10000")
    extra: dict[str, Any] = {"new_name": "Gamma Nifty Index Fund"}
    if action_kind == "DEMERGER":
        extra.update({"ratio_num": "1", "ratio_den": "1", "new_cost_pct": "40"})
    else:
        extra.update({"ratio_num": "1", "ratio_den": "1"})
    with world.client() as client:
        pv = client.post(
            "/api/corporate-actions/preview",
            json=_body(
                source,
                action_kind=action_kind,
                ex_date="2024-01-01",
                new_isin="INF000A01029",
                **extra,
            ),
            headers=ORIGIN,
        )
        assert pv.status_code == 200, pv.text
        saved = client.post(
            "/api/corporate-actions",
            json=_body(
                source,
                action_kind=action_kind,
                ex_date="2024-01-01",
                new_isin="INF000A01029",
                **extra,
            ),
            headers=ORIGIN,
        )
        assert saved.status_code == 200, saved.text
    target = resolve_isin_id(world.conn, "INF000A01029")
    assert target is not None
    row = world.conn.execute("SELECT kind, name FROM instruments WHERE id = ?", (target,)).fetchone()
    assert row["kind"] == "mutual_fund"
    _export_ok(world, tmp_path, f"{action_kind.lower()}-unknown")
    delete_action(world.conn, saved.json()["id"])
    _export_ok(world, tmp_path, f"{action_kind.lower()}-deleted")
    # Re-enter after deleting it: still accepted and exports.
    create_action(
        world.conn,
        parse_draft(
            instrument_id=source,
            action_kind=action_kind,
            ex_date="2024-01-01",
            new_isin="INF000A01029",
            **extra,
        ),
    )
    _export_ok(world, tmp_path, f"{action_kind.lower()}-reentered")


@pytest.mark.parametrize("action_kind", ["MERGER", "DEMERGER", "ISIN_CHANGE"])
def test_review5_1c_contradicting_prefix_is_refused(world: World, action_kind: str) -> None:
    fund = world.instrument("mutual_fund", "Gamma Nifty ETF", "INF000A01011")
    world.buy(world.acc_a, fund, "2020-01-10", "100", "10000")
    share = world.instrument("equity", "Alpha Ltd", "INE000A01011")
    world.buy(world.acc_a, share, "2020-01-10", "100", "10000")
    bodies = []
    for inst, new_isin in ((fund, "INE000A01099"), (share, "INF000A01099")):
        extra: dict[str, Any] = {"new_isin": new_isin}
        if action_kind == "DEMERGER":
            extra.update({"new_cost_pct": "40"})
        bodies.append(_body(inst, action_kind=action_kind, ex_date="2024-01-01", **extra))
    with world.client() as client:
        for body in bodies:
            r = client.post("/api/corporate-actions", json=body, headers=ORIGIN)
            assert r.status_code == 400, (body, r.text)
            detail = r.json()["detail"].lower()
            assert "typo" in detail or "prefix" in detail or "inf" in detail and "ine" in detail
    assert world.conn.execute(
        "SELECT count(*) FROM corporate_actions WHERE action_kind = ?", (action_kind,)
    ).fetchone()[0] == 0


# ---------------------------------------------------------------------------------------
# Review 2: split, bonus or demerger dated before a full merger can be entered/edited after
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["SPLIT", "BONUS", "DEMERGER"])
def test_review5_2_earlier_action_after_full_merger_in_both_orders(
    world: World, tmp_path: Path, kind: str
) -> None:
    p = world.instrument(name="Parent Ltd", isin="INE000A01011")
    c = world.instrument(name="Child Ltd", isin="INE000A01029")
    child = world.instrument(name="Result Ltd", isin="INE000A01037")
    world.buy(world.acc_a, p, "2020-01-10", "100", "1000")
    extra: dict[str, Any] = {"ex_date": "2021-01-01"}
    if kind == "SPLIT":
        extra.update({"ratio_num": "2", "ratio_den": "1"})
    elif kind == "BONUS":
        extra.update({"ratio_num": "1", "ratio_den": "1"})
    else:
        extra.update(
            {
                "ratio_num": "1",
                "ratio_den": "1",
                "new_instrument_id": child,
                "new_isin": "INE000A01037",
                "new_cost_pct": "40",
            }
        )
    action_body = _body(p, action_kind=kind, **extra)

    def expected() -> dict[int, tuple[Decimal, Decimal | None]]:
        _, _, held = _holdings(world)
        out: dict[int, tuple[Decimal, Decimal | None]] = {}
        for iid in (p, c, child):
            if iid in held and held[iid].units > 0:
                out[iid] = (held[iid].units, held[iid].cost_basis)
        return out

    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="MERGER",
            ex_date="2023-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=c,
        ),
    )
    with world.client() as client:
        pv = client.post("/api/corporate-actions/preview", json=action_body, headers=ORIGIN)
        assert pv.status_code == 200, pv.text
        pv_body = pv.json()
        if kind in ("SPLIT", "BONUS"):
            assert pv_body["units_after"] == "200", pv_body
            assert pv_body["accounts"] and pv_body["accounts"][0]["units_after"] == "200"
    first = create_action(world.conn, parse_draft(
        instrument_id=p,
        action_kind=kind,
        ex_date="2021-01-01",
        ratio_num=Decimal(extra["ratio_num"]),
        ratio_den=Decimal(extra["ratio_den"]),
        retained_cost_pct=(
            Decimal("100") - Decimal(extra["new_cost_pct"])
            if kind == "DEMERGER"
            else None
        ),
        new_instrument_id=extra.get("new_instrument_id"),
        new_isin=extra.get("new_isin"),
        new_cost_pct=extra.get("new_cost_pct"),
    ))
    after_merger_first = expected()
    if kind in ("SPLIT", "BONUS"):
        assert after_merger_first[c][0] == D(200)
    else:
        assert after_merger_first[c][0] == D(100) and after_merger_first[child][0] == D(100)
    # Delete and re-enter: same result.
    delete_action(world.conn, first)
    assert expected()[c][0] == D(100)
    second = create_action(world.conn, parse_draft(
        instrument_id=p,
        action_kind=kind,
        ex_date="2021-01-01",
        ratio_num=Decimal(extra["ratio_num"]),
        ratio_den=Decimal(extra["ratio_den"]),
        retained_cost_pct=(
            Decimal("100") - Decimal(extra["new_cost_pct"])
            if kind == "DEMERGER"
            else None
        ),
        new_instrument_id=extra.get("new_instrument_id"),
        new_isin=extra.get("new_isin"),
        new_cost_pct=extra.get("new_cost_pct"),
    ))
    assert expected() == after_merger_first
    # Editing the earlier action after the merger works too.
    edit_action(
        world.conn,
        second,
        parse_draft(
            instrument_id=p,
            action_kind=kind,
            ex_date="2021-06-01",
            ratio_num=Decimal(extra["ratio_num"]),
            ratio_den=Decimal(extra["ratio_den"]),
            retained_cost_pct=(
                Decimal("100") - Decimal(extra["new_cost_pct"])
                if kind == "DEMERGER"
                else None
            ),
            new_instrument_id=extra.get("new_instrument_id"),
            new_isin=extra.get("new_isin"),
            new_cost_pct=extra.get("new_cost_pct"),
        ),
    )
    assert expected() == after_merger_first
    _export_ok(world, tmp_path, f"{kind.lower()}-after")
    # The other order: delete both and enter the earlier action before the merger.
    with world.client() as client:
        listed = client.get(
            f"/api/corporate-actions?instrument_id={p}&include_history=true", headers=ORIGIN
        ).json()
        for a in listed:
            if a["status"] == "live":
                client.delete(f"/api/corporate-actions/{a['id']}", headers=ORIGIN)
    assert expected().get(p, (D(0), None))[0] == D(100)
    create_action(world.conn, parse_draft(
        instrument_id=p,
        action_kind=kind,
        ex_date="2021-06-01",
        ratio_num=Decimal(extra["ratio_num"]),
        ratio_den=Decimal(extra["ratio_den"]),
        retained_cost_pct=(
            Decimal("100") - Decimal(extra["new_cost_pct"])
            if kind == "DEMERGER"
            else None
        ),
        new_instrument_id=extra.get("new_instrument_id"),
        new_isin=extra.get("new_isin"),
        new_cost_pct=extra.get("new_cost_pct"),
    ))
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="MERGER",
            ex_date="2023-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=c,
        ),
    )
    assert expected() == after_merger_first
    _export_ok(world, tmp_path, f"{kind.lower()}-action-first")


# ---------------------------------------------------------------------------------------
# Review note 3a: later ISIN change of a company two others merged into on one day
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("link_before_second", [False, True])
def test_review5_3a_later_isin_change_after_two_mergers_into_one_company(
    world: World, tmp_path: Path, link_before_second: bool
) -> None:
    p = world.instrument(name="P Ltd", isin="INE000A01011")
    c = world.instrument(name="C Ltd", isin="INE000A01029")
    a = world.instrument(name="A Ltd", isin="INE000A01037")
    a2 = world.instrument(name="A New Ltd", isin="INE000A01045")
    world.buy(world.acc_a, p, "2020-01-10", "100", "10000")
    world.buy(world.acc_a, c, "2020-01-10", "50", "5000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=p,
            action_kind="MERGER",
            ex_date="2022-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=a,
        ),
    )
    link_draft = parse_draft(
        instrument_id=a,
        action_kind="ISIN_CHANGE",
        ex_date="2022-06-01",
        new_isin="INE000A01045",
        new_instrument_id=a2,
    )
    if link_before_second:
        link_id = create_action(world.conn, link_draft)
    create_action(
        world.conn,
        parse_draft(
            instrument_id=c,
            action_kind="MERGER",
            ex_date="2022-01-01",
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=a,
        ),
    )
    if not link_before_second:
        with world.client() as client:
            pv = client.post(
                "/api/corporate-actions/preview",
                json=_body(
                    a,
                    action_kind="ISIN_CHANGE",
                    ex_date="2022-06-01",
                    new_isin="INE000A01045",
                    new_instrument_id=a2,
                ),
                headers=ORIGIN,
            )
            assert pv.status_code == 200, pv.text
        link_id = create_action(world.conn, link_draft)
    _, _, held = _holdings(world)
    assert held[a2].units == D(150)
    _export_ok(world, tmp_path, f"merger-link-{link_before_second}")
    if link_before_second:
        # The second merger was entered after the link, so that link cannot be deleted first.
        with pytest.raises(CorporateActionError, match="Delete that action first"):
            delete_action(world.conn, link_id)
    else:
        # Delete the link and enter it again: accepted both times.
        delete_action(world.conn, link_id)
        assert _holdings(world)[2][a].units == D(150)
        create_action(world.conn, link_draft)
        assert _holdings(world)[2][a2].units == D(150)
        _export_ok(world, tmp_path, f"merger-relink-{link_before_second}")


# ---------------------------------------------------------------------------------------
# Review note 3b: CDSL rows under both ISINs of a linked share: skip one, add the other
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("skip_group", ["old", "new"])
def test_review5_3b_linked_cdsl_rows_accept_mixed_skip_and_add(
    world: World, tmp_path: Path, skip_group: str
) -> None:
    ext = "1208160011111111"
    _demat(world, ext)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    initial = zerodha(("OLD", "INE000A01011", "2020-01-10", "buy", "100", "100.00", "T1"))
    _import_cdsl(world, initial, "initial-tradebook.csv")
    assert _holdings(world)[2][old].units == D(100)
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
    prev, confirms = _preview_import(world, raw, "linked-cdsl.csv")
    groups = [g for g in prev.depository_groups if g.needs_answer]
    assert len(groups) == 2
    by_isin = {g.isin: g for g in groups}
    assert set(by_isin) == {"INE000A01011", "INE000A01029"}
    answers = {
        by_isin["INE000A01011"].group_key: "skip" if skip_group == "old" else "add",
        by_isin["INE000A01029"].group_key: "skip" if skip_group == "new" else "add",
    }
    res = commit_import(
        world.conn,
        world.cfg,
        prev,
        raw,
        depository_answers=answers,
        pan_confirmations=confirms,
    )
    assert res.import_file_id > 0
    expected = D(150) if skip_group == "old" else D(200)
    _, _, held = _holdings(world)
    assert held[new].units == expected
    _export_ok(world, tmp_path, f"mixed-{skip_group}")
    # Undo the import, then preview and import the same file again choosing the same answers.
    reverse_import(world.conn, res.import_file_id)
    assert _holdings(world)[2][new].units == D(100)
    prev2, confirms2 = _preview_import(world, raw, "linked-cdsl-again.csv")
    groups2 = [g for g in prev2.depository_groups if g.needs_answer]
    by_isin2 = {g.isin: g for g in groups2}
    answers2 = {
        by_isin2["INE000A01011"].group_key: "skip" if skip_group == "old" else "add",
        by_isin2["INE000A01029"].group_key: "skip" if skip_group == "new" else "add",
    }
    commit_import(
        world.conn,
        world.cfg,
        prev2,
        raw,
        depository_answers=answers2,
        pan_confirmations=confirms2,
    )
    assert _holdings(world)[2][new].units == expected
    _export_ok(world, tmp_path, f"mixed-{skip_group}-again")
    # Undo a later file while the mixed-answer import survives: the replay keeps its answers.
    extra = zerodha(("NEW", "INE000A01029", "2020-02-10", "buy", "5", "100.00", "T2"))
    res2, _ = _import_cdsl(world, extra, "extra-tradebook.csv")
    assert _holdings(world)[2][new].units == expected + D(5)
    reverse_import(world.conn, res2.import_file_id)
    assert _holdings(world)[2][new].units == expected
    _export_ok(world, tmp_path, f"mixed-{skip_group}-extra-undo")
