"""Issue #187: one stored row explains at most one row of an imported file.

All PANs, names and statements are made up. Expected figures are worked out by hand.
"""

from __future__ import annotations

import random
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from casparser.enums import TransactionType

from chavanni.core.ingest.conflicts import active_ledger_fingerprint
from chavanni.core.ingest.pipeline import preview_import, reverse_import
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.tax.gains import realized_gains
from fix122c_helpers import chavanni_file, setup
from test_issue138_leftovers_8 import (
    FY,
    PAN,
    SUMMARY_ISIN,
    D,
    _app_import,
    _choose_folio_link,
    _detailed,
    _fund_summary,
    _tradebook_file,
)

TRADE = {
    "raw": _tradebook_file(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-01-01", "buy", "100", "10.00", "P1"),
            ("PPFAS", SUMMARY_ISIN, "2025-09-01", "sell", "20", "12.00", "S1"),
        ]
    ),
    "name": "tradebook.csv",
}


def _original_cas(transactions=None, *, statement: str = "2025-09-30") -> dict:
    if transactions is None:
        transactions = [
            ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
            ("2025-09-01", TransactionType.REDEMPTION, 20, 240),
            ("2025-09-02", TransactionType.REDEMPTION, 20, 240),
        ]
    return _detailed(transactions, close=60, statement=statement, folio="111/1")


def _check_60_units_and_80_gain(conn) -> None:
    units, cost, unmatched, rep = _fund_summary(conn)
    assert units == D("60")
    assert cost == D("600")
    assert unmatched == []
    ledger = load_ledger(conn)
    report = realized_gains(ledger, FY, PAN)
    assert report.incomplete_rows == []
    assert sum((r.units for r in report.rows), D("0")) == D("40")
    assert sum((r.gain for r in report.rows), D("0")) == D("80.00")


@pytest.mark.parametrize("cas_first", [False, True])
def test_issue187_original_case_both_orders_and_reimport_after_undo(
    tmp_path: Path, cas_first: bool
):
    cas = _original_cas()
    files = [cas, TRADE] if cas_first else [TRADE, cas]
    cfg, conn = setup(tmp_path)
    try:
        results = []
        for spec in files:
            _prev, res = _app_import(conn, cfg, spec)
            results.append(res.import_file_id)
        _choose_folio_link(conn, "111/1")
        _check_60_units_and_80_gain(conn)
        # Importing the same file again, and a later statement with the same trades, adds nothing.
        _prev_same, res_same = _app_import(conn, cfg, cas)
        assert res_same.already_imported and res_same.inserted_events == 0
        _check_60_units_and_80_gain(conn)
        later = _original_cas(statement="2025-10-31")
        _prev_later, res_later = _app_import(conn, cfg, later)
        assert not res_later.already_imported and res_later.inserted_events == 0
        _check_60_units_and_80_gain(conn)
        # Undo the second file and import it again: same units, cost and gain.
        last = files[1]
        reverse_import(conn, results[1])
        # Without the last file the tradebook alone leaves 80 units (or the CAS alone 60);
        # re-importing it gives the same settled 60 units and ₹80 gain.
        _app_import(conn, cfg, last)
        _check_60_units_and_80_gain(conn)
    finally:
        conn.close()


@pytest.mark.parametrize("reverse_rows", [False, True])
def test_issue187_same_date_and_nearest_date_do_not_depend_on_file_row_order(
    tmp_path: Path, reverse_rows: bool
):
    """Stored broker sale is 1 Sep. CAS rows are 1 Sep and 2 Sep (or 2 Sep and 3 Sep)."""
    # Same date first: the 1 Sep row takes the 1 Sep broker sale, the 2 Sep row is new.
    rows = [
        ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
        ("2025-09-01", TransactionType.REDEMPTION, 20, 240),
        ("2025-09-02", TransactionType.REDEMPTION, 20, 240),
    ]
    if reverse_rows:
        rows = [rows[0], rows[2], rows[1]]
    cas = _original_cas(rows)
    cfg, conn = setup(tmp_path / "same")
    try:
        _app_import(conn, cfg, TRADE)
        _app_import(conn, cfg, cas)
        _choose_folio_link(conn, "111/1")
        _check_60_units_and_80_gain(conn)
    finally:
        conn.close()

    # Nearest date: stored sale is 1 Sep, file rows are 2 Sep and 3 Sep; the nearer 2 Sep
    # row is skipped and the 3 Sep row is new (60 units and ₹80 gain after the purchase match).
    rows2 = [
        ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
        ("2025-09-01", TransactionType.REDEMPTION, 20, 240),
        ("2025-09-03", TransactionType.REDEMPTION, 20, 240),
    ]
    if reverse_rows:
        rows2 = [rows2[0], rows2[2], rows2[1]]
    cas2 = _original_cas(rows2)
    cfg2, conn2 = setup(tmp_path / "nearest")
    try:
        _app_import(conn2, cfg2, TRADE)
        _app_import(conn2, cfg2, cas2)
        _choose_folio_link(conn2, "111/1")
        units, cost, unmatched, _rep = _fund_summary(conn2)
        assert units == D("60")
        assert cost == D("600")
        assert unmatched == []
        report = realized_gains(load_ledger(conn2), FY, PAN)
        assert sum((r.units for r in report.rows), D("0")) == D("40")
        assert sum((r.gain for r in report.rows), D("0")) == D("80.00")
    finally:
        conn2.close()


@pytest.mark.parametrize("stored_reverse", [False, True])
@pytest.mark.parametrize("file_reverse", [False, True])
def test_issue187_best_assignment_not_greedy_and_order_independent(
    tmp_path: Path, stored_reverse: bool, file_reverse: bool
):
    """Stored sales 1 Sep and 3 Sep; file redemptions 2 Sep and 3 Sep.

    Best assignment pairs 3 Sep with 3 Sep (same date) and 2 Sep with 1 Sep (nearest).
    A greedy match on the 2 Sep row can take the 3 Sep stored row because both are one day
    away, leaving 3 Sep to take the 1 Sep row (two days away).
    """
    stored = [
        ("PPFAS", SUMMARY_ISIN, "2025-09-01", "sell", "20", "12.00", "S1"),
        ("PPFAS", SUMMARY_ISIN, "2025-09-03", "sell", "20", "12.00", "S3"),
    ]
    if stored_reverse:
        stored.reverse()
    trade = {
        "raw": _tradebook_file(
            [("PPFAS", SUMMARY_ISIN, "2025-01-01", "buy", "100", "10.00", "P1"), *stored]
        ),
        "name": "tradebook.csv",
    }
    txns = [
        ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
        ("2025-09-02", TransactionType.REDEMPTION, 20, 240),
        ("2025-09-03", TransactionType.REDEMPTION, 20, 240),
    ]
    if file_reverse:
        txns = [txns[0], txns[2], txns[1]]
    cas = _detailed(txns, close=60, statement="2025-10-31", folio="111/1")
    cfg, conn = setup(tmp_path / f"best-{stored_reverse}-{file_reverse}")
    try:
        _app_import(conn, cfg, trade)
        prev = _preview_spec(conn, cas)
        sells = [d for d in prev.diff_events if d.event_type == "SELL"]
        assert len(sells) == 2
        assert [d.status for d in sells] == ["conflict", "conflict"]
        # Best assignment: distinct stored rows, with 3 Sep paired to 3 Sep and 2 Sep to 1 Sep.
        id_by_date = _stored_sells_by_date(conn)
        assert {str(d.trade_date): d.conflicting_event_id for d in sells} == {
            "2025-09-02": id_by_date["2025-09-01"],
            "2025-09-03": id_by_date["2025-09-03"],
        }
    finally:
        conn.close()


def _preview_spec(conn, spec):
    import contextlib
    from unittest.mock import patch

    raw = spec["raw"]
    cas = spec.get("cas")
    cm = (
        patch(
            "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
            return_value=cas,
        )
        if cas is not None
        else contextlib.nullcontext()
    )
    with cm:
        probe = preview_import(conn, raw, spec["name"])
        pans = {u.account_key: spec.get("pan", PAN) for u in probe.unconfirmed_accounts}
        return preview_import(conn, raw, spec["name"], pan_confirmations=pans)


def _stored_sells_by_date(conn) -> dict[str, int]:
    return {
        str(r["trade_date"]): int(r["id"])
        for r in conn.execute(
            """
            SELECT le.id, le.trade_date FROM ledger_events le
            JOIN instruments i ON i.id = le.instrument_id
            WHERE i.isin = ? AND le.event_type = 'SELL'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            """,
            (SUMMARY_ISIN,),
        )
    }


def test_issue187_two_stored_one_file_row_uses_nearest_only(tmp_path: Path):
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-01-01", "buy", "100", "10.00", "P1"),
                ("PPFAS", SUMMARY_ISIN, "2025-09-01", "sell", "20", "12.00", "S1"),
                ("PPFAS", SUMMARY_ISIN, "2025-09-02", "sell", "20", "12.00", "S2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    cas = _detailed(
        [
            ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
            ("2025-09-02", TransactionType.REDEMPTION, 20, 240),
        ],
        close=80,
        statement="2025-09-30",
        folio="111/1",
    )
    cfg, conn = setup(tmp_path)
    try:
        _app_import(conn, cfg, trade)
        rows = _stored_sells_by_date(conn)
        prev = _preview_spec(conn, cas)
        sells = [d for d in prev.diff_events if d.event_type == "SELL"]
        assert len(sells) == 1 and sells[0].status == "conflict"
        # Same date wins: the 2 Sep redemption names the 2 Sep stored sale.
        assert sells[0].conflicting_event_id == rows["2025-09-02"]
        # Leave the other stored row alone: skipping records only the matched stored row.
        _prev, res = _app_import(conn, cfg, cas)
        stored = {
            (str(r["trade_date"]), int(r["id"]))
            for r in conn.execute(
                "SELECT id, trade_date FROM ledger_events WHERE event_type = 'SELL' "
                "AND NOT EXISTS (SELECT 1 FROM ledger_events rev WHERE rev.event_type = 'REVERSAL' "
                "AND rev.related_event_id = ledger_events.id)"
            )
        }
        skipped = conn.execute(
            "SELECT ledger_fingerprint FROM skipped_conflicts WHERE import_file_id = ?",
            (res.import_file_id,),
        ).fetchall()
        fingerprints = {str(r[0]) for r in skipped}
        matched_fp = active_ledger_fingerprint(conn, rows["2025-09-02"])
        other_fp = active_ledger_fingerprint(conn, rows["2025-09-01"])
        assert matched_fp is not None and matched_fp[0] in fingerprints
        assert other_fp is not None and other_fp[0] not in fingerprints
        assert ("2025-09-02", rows["2025-09-02"]) in stored
        assert ("2025-09-01", rows["2025-09-01"]) in stored
    finally:
        conn.close()


def test_issue187_stored_row_reused_by_another_file_but_not_twice_by_one(tmp_path: Path):
    cfg, conn = setup(tmp_path)
    try:
        _app_import(conn, cfg, TRADE)
        cas_a = _original_cas(
            [
                ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
                ("2025-09-01", TransactionType.REDEMPTION, 20, 240),
            ],
            statement="2025-09-30",
        )
        _app_import(conn, cfg, cas_a)
        assert conn.execute("SELECT count(*) FROM skipped_conflicts").fetchone()[0] >= 1
        # Another statement with the same trade can still use the same stored row.
        cas_b = _original_cas(
            [
                ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
                ("2025-09-01", TransactionType.REDEMPTION, 20, 240),
            ],
            statement="2025-10-31",
        )
        prev_b, res_b = _app_import(conn, cfg, cas_b)
        assert [d.status for d in prev_b.diff_events if d.event_type == "SELL"] == [
            "conflict"
        ]
        assert res_b.inserted_events == 0
        # One file with two rows that both match the stored row uses it once: one conflict
        # and one new row.
        cas_c = _original_cas(
            [
                ("2025-01-01", TransactionType.PURCHASE, 100, 1000),
                ("2025-09-01", TransactionType.REDEMPTION, 20, 240),
                ("2025-09-01", TransactionType.REDEMPTION, 20, 240),
            ],
            statement="2025-11-30",
        )
        prev_c, _res_c = _app_import(conn, cfg, cas_c)
        statuses = [d.status for d in prev_c.diff_events if d.event_type == "SELL"]
        assert sorted(statuses) == ["conflict", "new"], prev_c.diff_events
        # Importing the same file again adds nothing.
        units_before = _fund_summary(conn)[0]
        prev_c2, res_c2 = _app_import(conn, cfg, cas_c)
        assert res_c2.inserted_events == 0 or res_c2.already_imported
        assert _fund_summary(conn)[0] == units_before
    finally:
        conn.close()

def test_issue187_random_files_without_conflict_pairs_keep_plain_new_rows(tmp_path: Path):
    """Random unrelated rows (no pair can match a stored row) are all plain new rows."""
    for seed in range(8):
        rng = random.Random(1870 + seed)
        cfg, conn = setup(tmp_path / str(seed))
        try:
            # Stored row: a buy of 7 units of one fund on 1 Jan 2025.
            stored = {
                "raw": chavanni_file(
                    [
                        (
                            "Stored",
                            PAN,
                            "mutual_fund",
                            SUMMARY_ISIN,
                            "STORED",
                            "Stored Fund",
                            "BUY",
                            "2025-01-01",
                            7,
                            10,
                            70,
                            0,
                        )
                    ]
                ),
                "name": "stored.csv",
            }
            _app_import(conn, cfg, stored)
            rows = []
            for idx in range(4):
                # Dates far apart, distinct units from the stored row, and alternating sides.
                day = f"2025-03-{10 + 3 * idx:02d}"
                side = "SELL" if idx % 2 else "BUY"
                qty = 11 + idx + (seed % 5)
                rows.append(
                    (
                        f"Fresh{idx}",
                        PAN,
                        "mutual_fund",
                        SUMMARY_ISIN,
                        f"FRESH{idx}",
                        "Fresh Fund",
                        side,
                        day,
                        qty,
                        10,
                        qty * 10,
                        0,
                    )
                )
            rng.shuffle(rows)
            spec = {"raw": chavanni_file(rows), "name": f"fresh-{seed}.csv"}
            prev = _preview_spec(conn, spec)
            assert [d.status for d in prev.diff_events] == ["new"] * len(rows)
            assert prev.new_count == len(rows) and prev.conflict_count == 0
            # The same rows in another order give the same plain statuses.
            rng.shuffle(rows)
            spec2 = {"raw": chavanni_file(rows), "name": f"fresh2-{seed}.csv"}
            prev2 = _preview_spec(conn, spec2)
            assert [d.status for d in prev2.diff_events] == ["new"] * len(rows)
        finally:
            conn.close()

def test_issue187_equal_rows_are_grouped_and_fast(tmp_path: Path):
    """Many equal daily rows (the slow review case) stay correct and complete quickly."""
    per_day, days = 10, 100
    start = date(2024, 1, 1)
    trade_rows = []
    txns = []
    for day_idx in range(days):
        day = start + timedelta(days=day_idx)
        for _ in range(per_day):
            trade_rows.append(
                ("PPFAS", SUMMARY_ISIN, day.isoformat(), "buy", "1", "10.00", f"T{len(txns)}")
            )
            txns.append((day.isoformat(), TransactionType.PURCHASE, 1, 10))
    trade = {"raw": _tradebook_file(trade_rows), "name": "many.csv"}
    cas = _detailed(
        txns,
        close=len(txns),
        statement=(start + timedelta(days=days + 5)).isoformat(),
        folio="111/1",
    )
    cfg, conn = setup(tmp_path)
    try:
        _app_import(conn, cfg, trade)
        stored_dates = {
            int(r["id"]): str(r["trade_date"])
            for r in conn.execute("SELECT id, trade_date FROM ledger_events WHERE event_type = 'BUY'")
        }
        started = time.perf_counter()
        prev = _preview_spec(conn, cas)
        elapsed = time.perf_counter() - started
        assert elapsed < 10.0, elapsed
        assert len(prev.diff_events) == len(txns)
        assert all(d.status == "conflict" for d in prev.diff_events)
        assert len({d.conflicting_event_id for d in prev.diff_events}) == len(txns)
        # Each row is paired with a stored row on the same date (same-date matches come first).
        for d in prev.diff_events:
            assert stored_dates[d.conflicting_event_id] == d.trade_date.isoformat()
    finally:
        conn.close()
