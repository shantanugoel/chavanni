"""Issue #191: same-day folio/broker rows pair one-to-one, and part settlement is released.

All PANs, names and statements are made up. Expected figures are worked out by hand.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import TransactionType

from ca_world import PAN_A, World
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.account_links import set_account_link
from chavanni.core.ledger.engine import compute_reconcile, load_ledger
from chavanni.core.tax.gains import realized_gains
from fix122c_helpers import PAN, SUMMARY_ISIN, chavanni_file, setup
from test_issue138_leftovers_8 import (
    FY,
    D,
    _app_import,
    _choose_folio_link,
    _detailed,
    _fund_summary,
    _tradebook_file,
)
from test_issue183_demat_statement_units import (
    _add_demat,
    _import,
    _ledger,
    _lot_units,
    _total_units,
    _two_demat_cas,
)


def _tradebook_with_sells(sells: int = 2) -> dict:
    return {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-01-01", "buy", "100", "10.00", "P1"),
                *[
                    ("PPFAS", SUMMARY_ISIN, "2025-09-01", "sell", "20", "12.00", f"S{i}")
                    for i in range(1, sells + 1)
                ],
            ]
        ),
        "name": "tradebook.csv",
    }


def _cas_with_redemptions(redemptions: int = 3) -> dict:
    return _detailed(
        [
            ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
            *[
                ("2025-09-01", TransactionType.REDEMPTION, 20, 240)
                for _ in range(redemptions)
            ],
        ],
        close=100 - 20 * redemptions,
        statement="2025-09-30",
        folio="111/1",
    )


def _check_40_units_cost_and_gain(conn, hostile_marker=None) -> None:
    units, cost, unmatched, _rep = _fund_summary(conn)
    assert units == D("40"), hostile_marker
    assert cost == D("400"), hostile_marker
    assert unmatched == [], hostile_marker
    ledger = load_ledger(conn)
    report = realized_gains(ledger, FY, PAN)
    assert report.incomplete_rows == []
    assert sum((r.units for r in report.rows), D("0")) == D("60"), hostile_marker
    assert sum((r.gain for r in report.rows), D("0")) == D("120.00"), hostile_marker


@pytest.mark.parametrize("cas_first", [False, True])
def test_issue191_folio_sale_beside_equal_broker_sales_all_orders(
    tmp_path: Path, cas_first: bool
):
    cas = _cas_with_redemptions(3)
    trade = _tradebook_with_sells(2)
    files = [cas, trade] if cas_first else [trade, cas]
    cfg, conn = setup(tmp_path)
    try:
        import_ids = []
        for spec in files:
            _prev, res = _app_import(conn, cfg, spec)
            import_ids.append(res.import_file_id)
        _choose_folio_link(conn, "111/1")
        _check_40_units_cost_and_gain(conn, "skip")

        # Undo the second file and import it again: the same figures.
        reverse_import(conn, import_ids[1])
        _app_import(conn, cfg, files[1])
        _check_40_units_cost_and_gain(conn, "undo-reimport-last")

        # Undo the first file too and import both again in order.
        reverse_import(conn, import_ids[0])
        for spec in files:
            _app_import(conn, cfg, spec)
        _check_40_units_cost_and_gain(conn, "undo-reimport-both")
    finally:
        conn.close()


def _import_with_conflict_resolution(conn, cfg, spec: dict, resolution: str):
    raw = spec["raw"]
    cas = spec.get("cas")
    cm = (
        patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas)
        if cas is not None
        else contextlib.nullcontext()
    )
    with cm:
        asked = preview_import(conn, raw, spec["name"]).unconfirmed_accounts
        pans = {u.account_key: spec.get("pan", PAN) for u in asked}
        prev = preview_import(conn, raw, spec["name"], pan_confirmations=pans)
        answers = {g.group_key: "add" for g in prev.depository_groups if g.needs_answer}
        res = commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations=pans,
            depository_answers=answers,
            conflict_resolutions={
                d.row_index: resolution for d in prev.diff_events if d.status == "conflict"
            },
        )
    return prev, res


@pytest.mark.parametrize("cas_first", [False, True])
def test_issue191_replace_existing_folio_sale_same_as_skip(tmp_path: Path, cas_first: bool):
    cas = _cas_with_redemptions(3)
    trade = _tradebook_with_sells(2)
    files = [cas, trade] if cas_first else [trade, cas]
    cfg, conn = setup(tmp_path)
    try:
        _app_import(conn, cfg, files[0])
        prev, res = _import_with_conflict_resolution(conn, cfg, files[1], "replace_existing")
        if cas_first:
            assert [(d.event_type, d.status) for d in prev.diff_events] == [
                ("BUY", "conflict"),
                ("SELL", "conflict"),
                ("SELL", "conflict"),
            ]
        _choose_folio_link(conn, "111/1")
        _check_40_units_cost_and_gain(conn, "replace")
        reverse_import(conn, res.import_file_id)
        _import_with_conflict_resolution(conn, cfg, files[1], "replace_existing")
        _check_40_units_cost_and_gain(conn, "replace-undo-reimport")
    finally:
        conn.close()


def test_issue191_replace_existing_equals_importing_only_the_new_file(tmp_path: Path):
    cas = _cas_with_redemptions(2)
    trade = _tradebook_with_sells(2)
    cfg, conn = setup(tmp_path / "replaced")
    cfg_new, conn_new = setup(tmp_path / "new")
    try:
        _app_import(conn, cfg, cas)
        _import_with_conflict_resolution(conn, cfg, trade, "replace_existing")
        _choose_folio_link(conn, "111/1")
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert units == D("60")
        assert cost == D("600")
        assert unmatched == []
        report = realized_gains(load_ledger(conn), FY, PAN)
        assert sum((r.units for r in report.rows), D("0")) == D("40")
        assert sum((r.gain for r in report.rows), D("0")) == D("80.00")

        _app_import(conn_new, cfg_new, trade)
        new_units, new_cost, new_unmatched, _new_rep = _fund_summary(conn_new)
        assert (units, cost, unmatched) == (new_units, new_cost, new_unmatched)
        new_report = realized_gains(load_ledger(conn_new), FY, PAN)
        assert sum((r.units for r in new_report.rows), D("0")) == D("40")
        assert sum((r.gain for r in new_report.rows), D("0")) == D("80.00")
    finally:
        conn.close()
        conn_new.close()


def _purchase_tradebook() -> dict:
    return {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-09", "buy", "20", "10.00", "B1"),
                ("PPFAS", SUMMARY_ISIN, "2025-02-09", "buy", "20", "10.00", "B2"),
            ]
        ),
        "name": "buys.csv",
    }


def _purchase_cas() -> dict:
    return _detailed(
        [
            ("2025-02-09", TransactionType.PURCHASE, 20, 200),
            ("2025-02-09", TransactionType.PURCHASE, 20, 200),
            ("2025-02-09", TransactionType.PURCHASE, 20, 200),
        ],
        close=60,
        statement="2025-02-28",
        folio="111/1",
    )


@pytest.mark.parametrize("cas_first", [False, True])
def test_issue191_equal_folio_and_broker_purchases_pair_one_to_one(
    tmp_path: Path, cas_first: bool
):
    cas = _purchase_cas()
    trade = _purchase_tradebook()
    files = [cas, trade] if cas_first else [trade, cas]
    cfg, conn = setup(tmp_path)
    try:
        for spec in files:
            _app_import(conn, cfg, spec)
        _choose_folio_link(conn, "111/1")
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert units == D("60")
        assert cost == D("600")
        assert unmatched == []
        assert all(r.status == "match" for r in compute_reconcile(load_ledger(conn)) if r.isin == SUMMARY_ISIN)
    finally:
        conn.close()


def _part_settlement_files(year: str):
    broker_file = chavanni_file(
        [("Broker", PAN_A, "equity", "INE040A01034", "", "HDFC BANK LTD", "BUY", f"{year}-01-10", 10, 100, 1000, 0)]
    )
    jan11, model11 = _two_demat_cas(
        "jan11", f"11-01-{year}", "INE040A01034", "HDFC BANK LTD", 4, 6
    )
    jan31, model31 = _two_demat_cas(
        "jan31", f"31-01-{year}", "INE040A01034", "HDFC BANK LTD", 4, 10
    )
    return {
        "broker": (broker_file, "broker.csv", None),
        "jan11": (jan11["raw"], jan11["name"], model11),
        "jan31": (jan31["raw"], jan31["name"], model31),
    }


def _check_part_settlement(w: World) -> None:
    ledger, rep = _ledger(w)
    assert _total_units(ledger, rep) == D("14")
    assert _lot_units(ledger, rep, "Broker") == D("10")
    assert _lot_units(ledger, rep, "1208160011111111") == D("4")
    assert _lot_units(ledger, rep, "1208160022222222") == D("0")
    broker_lots = [
        lot for lot in rep.open_lots if lot.account_id in ledger.accounts
        and ledger.accounts[lot.account_id].external_id == "Broker"
    ]
    assert sum((lot.remaining_cost for lot in broker_lots), D("0")) == D("1000")
    assert all(r.status == "match" for r in compute_reconcile(ledger)), compute_reconcile(ledger)
    assert all(
        not lot.cost_known
        for lot in rep.open_lots
        if lot.account_id in ledger.accounts
        and ledger.accounts[lot.account_id].external_id == "1208160011111111"
    )
    assert not [m for m in rep.closed_matches]


@pytest.mark.parametrize("order", [
    ("broker", "jan11", "jan31"),
    ("jan11", "jan31", "broker"),
    ("jan31", "jan11", "broker"),
    ("broker", "jan31", "jan11"),
])
@pytest.mark.parametrize("year", ["2025", "2024"])
def test_issue191_part_settlement_releases_only_the_proven_units(
    tmp_path: Path, order: tuple[str, str, str], year: str
):
    files = _part_settlement_files(year)
    w = World(tmp_path)
    try:
        _add_demat(w, "1208160011111111")
        _add_demat(w, "1208160022222222")
        import_ids = {}
        for key in order:
            raw, filename, cas = files[key]
            _prev, res = _import(w, raw, filename, cas)
            import_ids[key] = res.import_file_id
        ids = {r[0]: int(r[1]) for r in w.conn.execute("SELECT external_id, id FROM accounts")}
        set_account_link(w.conn, ids["Broker"], ids["1208160022222222"])
        _check_part_settlement(w)

        # Undo the last statement and import it again.
        report_key = "jan31"
        reverse_import(w.conn, import_ids[report_key])
        raw, filename, cas = files[report_key]
        _import(w, raw, filename, cas)
        _check_part_settlement(w)

        # Undo the broker purchase too and import it again.
        reverse_import(w.conn, import_ids["broker"])
        raw, filename, cas = files["broker"]
        _import(w, raw, filename, cas)
        _check_part_settlement(w)
    finally:
        w.conn.close()


def _first_active_event(conn, event_type: str, *, broker_only: bool = False) -> int:
    sql = (
        "SELECT le.id FROM ledger_events le JOIN accounts a ON a.id = le.account_id "
        "WHERE le.event_type = ? AND NOT EXISTS ("
        "SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' "
        "AND r.related_event_id = le.id)"
    )
    params: list[object] = [event_type]
    if broker_only:
        sql += " AND a.kind != 'mf_folio'"
    sql += " ORDER BY le.id LIMIT 1"
    return int(conn.execute(sql, tuple(params)).fetchone()[0])


@pytest.mark.parametrize("cas_first", [False, True])
def test_issue191_editing_paired_broker_sale_keeps_pairing(
    tmp_path: Path, cas_first: bool
):
    from chavanni.core.ledger.mutations import edit_event
    from chavanni.core.ledger_export import export_ledger_archive

    cas = _cas_with_redemptions(3)
    trade = _tradebook_with_sells(2)
    cfg, conn = setup(tmp_path / "live")
    try:
        if cas_first:
            _app_import(conn, cfg, cas)
            _import_with_conflict_resolution(conn, cfg, trade, "replace_existing")
        else:
            _app_import(conn, cfg, trade)
            _app_import(conn, cfg, cas)
        _choose_folio_link(conn, "111/1")
        _check_40_units_cost_and_gain(conn, "before edit")

        sale_id = _first_active_event(conn, "SELL", broker_only=True)
        first = edit_event(conn, sale_id, price="12.5", amount="250")
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert (units, cost, unmatched) == (D("40"), D("400"), [])
        report = realized_gains(load_ledger(conn), FY, PAN)
        assert sum((r.units for r in report.rows), D("0")) == D("60")
        assert sum((r.gain for r in report.rows), D("0")) == D("130.00")

        second = edit_event(conn, first["id"], price="13", amount="260")
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert (units, cost, unmatched) == (D("40"), D("400"), [])
        report = realized_gains(load_ledger(conn), FY, PAN)
        assert sum((r.gain for r in report.rows), D("0")) == D("140.00")
        assert second["id"] != sale_id

        archive = export_ledger_archive(conn)
        cfg2, conn2 = setup(tmp_path / "archive")
        try:
            prev = preview_import(conn2, archive, "ledger.zip")
            commit_import(conn2, cfg2, prev, archive)
            _choose_folio_link(conn2, "111/1")
            units2, cost2, unmatched2, _rep2 = _fund_summary(conn2)
            assert (units2, cost2, unmatched2) == (D("40"), D("400"), [])
            report2 = realized_gains(load_ledger(conn2), FY, PAN)
            assert sum((r.gain for r in report2.rows), D("0")) == D("140.00")
        finally:
            conn2.close()
    finally:
        conn.close()


def test_issue191_editing_paired_broker_purchase_keeps_pairing_and_link(tmp_path: Path):
    from chavanni.core.ledger.mutations import edit_event

    cas = _detailed(
        [
            ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
            ("2025-09-01", TransactionType.REDEMPTION, 20, 240),
        ],
        close=80,
        statement="2025-09-30",
        folio="111/1",
    )
    trade = {
        "raw": _tradebook_file(
            [("PPFAS", SUMMARY_ISIN, "2025-01-01", "buy", "100", "10.00", "P1")]
        ),
        "name": "tradebook.csv",
    }
    cfg, conn = setup(tmp_path)
    try:
        _app_import(conn, cfg, trade)
        _app_import(conn, cfg, cas)
        _choose_folio_link(conn, "111/1")
        assert _fund_summary(conn)[:3] == (D("80"), D("800"), [])

        buy_id = _first_active_event(conn, "BUY", broker_only=True)
        first = edit_event(conn, buy_id, price="11", amount="1100")
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert (units, cost, unmatched) == (D("80"), D("880"), [])
        report = realized_gains(load_ledger(conn), FY, PAN)
        assert sum((r.gain for r in report.rows), D("0")) == D("20.00")

        edit_event(conn, first["id"], price="12", amount="1200")
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert (units, cost, unmatched) == (D("80"), D("960"), [])
        report = realized_gains(load_ledger(conn), FY, PAN)
        assert sum((r.gain for r in report.rows), D("0")) == D("0.00")
    finally:
        conn.close()


def _keep_one_broker(w) -> None:
    """Close the test world's unused broker, so a new broker's only demat is certain."""
    w.conn.execute("UPDATE accounts SET status = 'inactive' WHERE external_id = 'A1'")
    w.conn.commit()


def _one_demat_part_files(year: str):
    broker_file = chavanni_file(
        [("Broker", PAN_A, "equity", "INE040A01034", "", "HDFC BANK LTD", "BUY", f"{year}-01-10", 10, 100, 1000, 0)]
    )
    from test_issue183_demat_statement_units import _statement_spec

    jan11, model11 = _statement_spec("o-jan11", f"11-01-{year}", "11111111", "INE040A01034", "HDFC BANK LTD", 6)
    jan31, model31 = _statement_spec("o-jan31", f"31-01-{year}", "11111111", "INE040A01034", "HDFC BANK LTD", 10)
    return {
        "broker": (broker_file, "broker.csv", None),
        "jan11": (jan11["raw"], jan11["name"], model11),
        "jan31": (jan31["raw"], jan31["name"], model31),
    }


@pytest.mark.parametrize("order", [
    ("broker", "jan11", "jan31"),
    ("jan11", "jan31", "broker"),
    ("jan31", "jan11", "broker"),
    ("broker", "jan31", "jan11"),
])
@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("year", ["2025", "2024"])
def test_issue191_one_demat_part_settlement_releases_only_proven_units(
    tmp_path: Path, order: tuple[str, str, str], linked: bool, year: str
):
    files = _one_demat_part_files(year)
    w = World(tmp_path)
    try:
        _add_demat(w, "1208160011111111")
        if not linked:
            _keep_one_broker(w)
        import_ids = {}
        for key in order:
            raw, filename, cas = files[key]
            _prev, res = _import(w, raw, filename, cas)
            import_ids[key] = res.import_file_id
        if linked:
            ids = {r[0]: int(r[1]) for r in w.conn.execute("SELECT external_id, id FROM accounts")}
            set_account_link(w.conn, ids["Broker"], ids["1208160011111111"])
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("10")
        assert _lot_units(ledger, rep, "Broker") == D("10")
        assert _lot_units(ledger, rep, "1208160011111111") == D("0")
        broker_lots = [
            lot for lot in rep.open_lots if lot.account_id in ledger.accounts
            and ledger.accounts[lot.account_id].external_id == "Broker"
        ]
        assert sum((lot.remaining_cost for lot in broker_lots), D("0")) == D("1000")
        assert all(r.status == "match" for r in compute_reconcile(ledger)), compute_reconcile(ledger)
        assert not [m for m in rep.closed_matches]

        reverse_import(w.conn, import_ids["jan31"])
        raw, filename, cas = files["jan31"]
        _import(w, raw, filename, cas)
        reverse_import(w.conn, import_ids["broker"])
        raw, filename, cas = files["broker"]
        _import(w, raw, filename, cas)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("10")
        assert _lot_units(ledger, rep, "1208160011111111") == D("0")
    finally:
        w.conn.close()


def test_issue191_one_demat_part_settlement_keeps_real_opening_units(tmp_path: Path):
    from test_issue183_demat_statement_units import _statement_spec

    w = World(tmp_path)
    try:
        _add_demat(w, "1208160011111111")
        broker_file = chavanni_file(
            [("Broker", PAN_A, "equity", "INE040A01034", "", "HDFC BANK LTD", "BUY", "2025-01-10", 10, 100, 1000, 0)]
        )
        jan1, m1 = _statement_spec("o-jan1", "01-01-2025", "11111111", "INE040A01034", "HDFC BANK LTD", 5)
        jan11, m11 = _statement_spec("o-jan11b", "11-01-2025", "11111111", "INE040A01034", "HDFC BANK LTD", 11)
        jan31, m31 = _statement_spec("o-jan31b", "31-01-2025", "11111111", "INE040A01034", "HDFC BANK LTD", 15)
        for raw, name, cas in [
            (jan1["raw"], jan1["name"], m1),
            (broker_file, "broker.csv", None),
            (jan11["raw"], jan11["name"], m11),
            (jan31["raw"], jan31["name"], m31),
        ]:
            _import(w, raw, name, cas)
        ids = {r[0]: int(r[1]) for r in w.conn.execute("SELECT external_id, id FROM accounts")}
        set_account_link(w.conn, ids["Broker"], ids["1208160011111111"])
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("15")
        assert _lot_units(ledger, rep, "Broker") == D("10")
        assert _lot_units(ledger, rep, "1208160011111111") == D("5")
        assert all(r.status == "match" for r in compute_reconcile(ledger)), compute_reconcile(ledger)
    finally:
        w.conn.close()


@pytest.mark.parametrize("cas_first", [False, True])
def test_issue191_keep_both_counts_all_sales(tmp_path: Path, cas_first: bool):
    cas = _cas_with_redemptions(3)
    trade = _tradebook_with_sells(2)
    cfg, conn = setup(tmp_path)
    try:
        first, second = (cas, trade) if cas_first else (trade, cas)
        _app_import(conn, cfg, first)
        _import_with_conflict_resolution(conn, cfg, second, "keep_both")
        _choose_folio_link(conn, "111/1")
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert units == D("100")
        assert cost == D("1000")
        assert unmatched == []
        report = realized_gains(load_ledger(conn), FY, PAN)
        assert sum((r.units for r in report.rows), D("0")) == D("100")
        assert sum((r.gain for r in report.rows), D("0")) == D("200.00")
    finally:
        conn.close()


def test_issue191_editing_paired_sale_units_or_date_does_not_drop_visible_sale(
    tmp_path: Path,
):
    from chavanni.core.ledger.mutations import edit_event

    cas = _cas_with_redemptions(3)
    trade = _tradebook_with_sells(2)
    cfg, conn = setup(tmp_path / "units")
    try:
        _app_import(conn, cfg, trade)
        _app_import(conn, cfg, cas)
        _choose_folio_link(conn, "111/1")
        sale_id = _first_active_event(conn, "SELL", broker_only=True)
        edit_event(conn, sale_id, quantity="10", price="12", amount="120")
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert (units, cost, unmatched) == (D("50"), D("500"), [])
        report = realized_gains(load_ledger(conn), FY, PAN)
        assert sum((r.units for r in report.rows), D("0")) == D("50")
        assert sum((r.gain for r in report.rows), D("0")) == D("100.00")
    finally:
        conn.close()

    cfg2, conn2 = setup(tmp_path / "date")
    try:
        _app_import(conn2, cfg2, trade)
        _app_import(conn2, cfg2, cas)
        _choose_folio_link(conn2, "111/1")
        sale_id = _first_active_event(conn2, "SELL", broker_only=True)
        edit_event(conn2, sale_id, trade_date="2025-09-02")
        units, cost, unmatched, _rep = _fund_summary(conn2)
        assert (units, cost, unmatched) == (D("40"), D("400"), [])
        report = realized_gains(load_ledger(conn2), FY, PAN)
        assert sum((r.gain for r in report.rows), D("0")) == D("120.00")
    finally:
        conn2.close()


def test_issue191_one_demat_part_settlement_across_isin_change(tmp_path: Path):
    from chavanni.core.ledger.corporate_actions import create_action, parse_draft
    from test_issue183_demat_statement_units import _statement_spec

    old_isin, new_isin = "INE000A01011", "INE000A01029"
    w = World(tmp_path)
    try:
        _add_demat(w, "1208160011111111")
        old = w.instrument("equity", "OLD Ltd", old_isin)
        new = w.instrument("equity", "NEW Ltd", new_isin)
        broker_file = chavanni_file(
            [("Broker", PAN_A, "equity", old_isin, "", "OLD Ltd", "BUY", "2025-01-10", 10, 100, 1000, 0)]
        )
        jan11, m11 = _statement_spec("isin-jan11", "11-01-2025", "11111111", new_isin, "NEW Ltd", 6)
        jan31, m31 = _statement_spec("isin-jan31", "31-01-2025", "11111111", new_isin, "NEW Ltd", 10)
        for raw, name, cas in [
            (broker_file, "broker.csv", None),
            (jan11["raw"], jan11["name"], m11),
            (jan31["raw"], jan31["name"], m31),
        ]:
            _import(w, raw, name, cas)
        ids = {r[0]: int(r[1]) for r in w.conn.execute("SELECT external_id, id FROM accounts")}
        set_account_link(w.conn, ids["Broker"], ids["1208160011111111"])
        create_action(
            w.conn,
            parse_draft(
                instrument_id=old,
                action_kind="ISIN_CHANGE",
                ex_date="2025-01-11",
                ratio_num="1",
                ratio_den="1",
                new_isin=new_isin,
                new_instrument_id=new,
            ),
        )
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("10")
        assert _lot_units(ledger, rep, "Broker") == D("10")
        assert _lot_units(ledger, rep, "1208160011111111") == D("0")
        assert all(r.status == "match" for r in compute_reconcile(ledger)), compute_reconcile(ledger)
    finally:
        w.conn.close()


@pytest.mark.parametrize(
    ("brokers", "units_at_demat", "expected"),
    [
        # (broker, units bought on 10 Jan, where they settle). Worked out by hand.
        ([("A", 10, "outside")], (12, 12), "22"),  # 12 in the demat, A's 10 elsewhere
        ([("A", 10, None)], (12, 12), "22"),  # another broker account exists: where is unknown
        ([("A", 10, None), ("B", 4, None)], (12, 12), "26"),
        ([("A", 3, "demat"), ("B", 10, "outside")], (12, 15), "25"),  # 12 real + A's 3, B's 10
        ([("A", 10, "demat")], (6, 12), "12"),  # A's 10 settled in two parts, 2 real
    ],
)
@pytest.mark.parametrize("statements_first", [False, True])
def test_issue191_one_demat_release_counts_only_brokers_of_that_demat(
    tmp_path: Path, brokers, units_at_demat, expected, statements_first
):
    from test_issue183_demat_statement_units import _statement_spec

    w = World(tmp_path)
    try:
        _add_demat(w, "1208160011111111")
        files = [
            (
                chavanni_file(
                    [(name, PAN_A, "equity", "INE040A01034", "", "HDFC BANK LTD", "BUY",
                      "2025-01-10", units, 100, 100 * units, 0)]
                ),
                f"{name}.csv",
                None,
            )
            for name, units, _link in brokers
        ]
        statements = []
        for key, day, units in zip(("b3-a", "b3-b"), ("11-01-2025", "31-01-2025"), units_at_demat, strict=True):
            spec, model = _statement_spec(key, day, "11111111", "INE040A01034", "HDFC BANK LTD", units)
            statements.append((spec["raw"], spec["name"], model))
        for raw, name, cas in statements + files if statements_first else files + statements:
            _import(w, raw, name, cas)
        ids = {r[0]: int(r[1]) for r in w.conn.execute("SELECT external_id, id FROM accounts")}
        for name, _units, link in brokers:
            if link == "outside":
                set_account_link(w.conn, ids[name], None, outside=True)
            elif link == "demat":
                set_account_link(w.conn, ids[name], ids["1208160011111111"])
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D(expected)
        for name, units, _link in brokers:
            assert _lot_units(ledger, rep, name) == D(units)
    finally:
        w.conn.close()


def test_issue191_outside_broker_is_not_inside_the_only_demat_after_settlement(tmp_path: Path):
    """12 units in the demat long after the trade, and an outside broker's own 10: 22."""
    from test_issue183_demat_statement_units import _statement_spec

    w = World(tmp_path)
    try:
        _add_demat(w, "1208160011111111")
        raw = chavanni_file(
            [("A", PAN_A, "equity", "INE040A01034", "", "HDFC BANK LTD", "BUY", "2025-01-10", 10, 100, 1000, 0)]
        )
        _import(w, raw, "A.csv", None)
        ids = {r[0]: int(r[1]) for r in w.conn.execute("SELECT external_id, id FROM accounts")}
        set_account_link(w.conn, ids["A"], None, outside=True)
        spec, model = _statement_spec("late", "31-03-2025", "11111111", "INE040A01034", "HDFC BANK LTD", 12)
        _import(w, spec["raw"], spec["name"], model)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("22")
        assert all(r.status == "match" for r in compute_reconcile(ledger)), compute_reconcile(ledger)
    finally:
        w.conn.close()
