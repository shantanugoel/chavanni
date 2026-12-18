"""Fifth review round for PR #122: statement balances never invent lots, CDSL rows date a
settlement only when they prove a holiday, and the cut-point search always settles."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import TransactionType

from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import compute_reconcile, load_ledger
from chavanni.core.ledger.mutations import delete_events
from fix122c_helpers import (
    HDFC,
    PAN,
    SUMMARY_ISIN,
    assert_all_same,
    demat_cas_model,
    holdings_units,
    import_file,
    run_every_order,
    setup,
    snapshot,
    zerodha_file,
)
from test_fix122d import _detailed_cas, _units, cas_spec

BO = "1208160012345678"


def _cdsl(rows: list[tuple[str, int, str]]) -> bytes:
    """One CDSL file with several market rows: (DD-MM-YYYY, quantity, CR or DR)."""
    head = (
        f'"BO ID","{BO}"\n"PAN","{PAN}"\n\n'
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit",'
        '"Quantity","Current Balance","Counter Party BO ID","Description"\n'
    )
    return (
        head
        + "".join(
            f'"{day}","S{i}","{HDFC}","HDFC BANK LTD EQ","{side}","{qty}.000","0.000",'
            f'"1208160000000000","Market {"Purchase" if side == "CR" else "Sale"}"\n'
            for i, (day, qty, side) in enumerate(rows)
        )
    ).encode()


def _book(rows: list[tuple[str, str, int]]) -> dict:
    return {
        "raw": zerodha_file(
            [
                ("HDFCBANK", HDFC, day, side, str(qty), "100.00", f"T{i}")
                for i, (day, side, qty) in enumerate(rows)
            ]
        ),
        "name": "tradebook.csv",
    }


def _cas(day: str, *accounts: tuple[str, int]) -> dict:
    return cas_spec(
        f"cas-{day}",
        demat_cas_model(
            day,
            [
                {
                    "client_id": client,
                    "equities": [(HDFC, "HDFC Bank Ltd", qty, 100)] if qty else [],
                }
                for client, qty in accounts
            ],
        ),
    )


# --- A detailed fund CAS's closing balance moves units between folios; it never adds any ------


def test_fund_purchase_in_tradebook_and_detailed_cas_is_counted_once(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1")]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "detailed",
            _detailed_cas(
                "2025-04-30",
                "12345678/90",
                [("2025-02-05", TransactionType.PURCHASE, 100, 1000, 10)],
                close=100,
                nav=20,
                cost=1000,
            ),
        ),
    ]
    for i, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / str(i))
        for j in order:
            _import_as_the_app_does(conn, cfg, specs[j])
        assert holdings_units(conn, SUMMARY_ISIN) == 100, order
        (holding,) = snapshot(conn)["holdings"]
        assert Decimal(holding[2]) == 1000, order
        conn.close()


def _import_as_the_app_does(conn, cfg, spec: dict) -> None:
    """Preview again once the PAN is confirmed, then leave every possible copy skipped."""
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=spec.get("cas")
    ):
        asked = preview_import(conn, spec["raw"], spec["name"]).unconfirmed_accounts
        pans = {u.account_key: PAN for u in asked}
        prev = preview_import(conn, spec["raw"], spec["name"], pan_confirmations=pans)
        commit_import(conn, cfg, prev, spec["raw"], pan_confirmations=pans)


def test_deleting_the_only_purchase_of_a_detailed_cas_leaves_nothing(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    import_file(
        conn,
        cfg,
        cas_spec(
            "detailed",
            _detailed_cas(
                "2025-04-30",
                "12345678/90",
                [("2025-02-05", TransactionType.PURCHASE, 100, 1000, 10)],
                close=100,
                nav=20,
                cost=1000,
            ),
        ),
    )
    (buy,) = [e for e in load_ledger(conn).events if e.event_type == "BUY"]
    delete_events(conn, [buy.id])
    assert holdings_units(conn, SUMMARY_ISIN) == 0
    (row,) = compute_reconcile(load_ledger(conn))
    assert (row.reported_units, row.computed_units, row.status) == (100, 0, "mismatch")
    conn.close()


# --- CDSL rows and trades on neighbouring days -----------------------------------------------


@pytest.mark.parametrize("statement", ["2025-08-29", "2025-08-31"])
def test_buys_on_two_days_with_their_cdsl_credits(tmp_path: Path, statement: str) -> None:
    specs = [
        _book([("2025-08-28", "buy", 10), ("2025-08-29", "buy", 15)]),
        _cas(statement, ("12345678", 10)),
        {"raw": _cdsl([("29-08-2025", 10, "CR"), ("01-09-2025", 15, "CR")]), "name": "c.csv"},
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 25
    assert all(r[6] == "match" for r in first["reconcile"])


@pytest.mark.parametrize(
    ("credits", "side", "statement", "expected"),
    [
        ([("29-08-2025", 10, "CR")], "buy", 60, 70),
        ([("29-08-2025", 10, "CR"), ("01-09-2025", 10, "CR")], "buy", 60, 70),
        # The file starts on Monday: that credit is Friday's purchase, not Thursday's.
        ([("01-09-2025", 10, "CR")], "buy", 60, 70),
        ([("29-08-2025", 10, "DR")], "sell", 40, 30),
        ([("29-08-2025", 10, "DR"), ("01-09-2025", 10, "DR")], "sell", 40, 30),
    ],
)
def test_older_units_in_no_file_stay_counted_once_with_cdsl_rows(
    tmp_path: Path, credits: list, side: str, statement: int, expected: int
) -> None:
    specs = [
        _book([("2025-08-28", side, 10), ("2025-08-29", side, 10)]),
        _cas("2025-08-31", ("12345678", statement)),
        {"raw": _cdsl(credits), "name": "c.csv"},
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == expected


def test_sells_on_two_days_reconcile_with_their_cdsl_debits(tmp_path: Path) -> None:
    specs = [
        _book([("2025-01-06", "buy", 50), ("2025-08-28", "sell", 10), ("2025-08-29", "sell", 15)]),
        _cas("2025-08-31", ("12345678", 40)),
        {"raw": _cdsl([("29-08-2025", 10, "DR"), ("01-09-2025", 15, "DR")]), "name": "c.csv"},
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 25
    assert all(r[6] == "match" for r in first["reconcile"])


def test_cdsl_credit_proves_a_holiday_when_older_units_are_in_no_file(tmp_path: Path) -> None:
    """Thursday's purchase arrives on Monday, so Friday was a holiday and the CAS lacks it."""
    specs = [
        _book([("2025-08-28", "buy", 10)]),
        _cas("2025-08-31", ("12345678", 50)),
        {"raw": _cdsl([("01-09-2025", 10, "CR")]), "name": "c.csv"},
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 60


# --- The search for a cut point always settles -----------------------------------------------


def test_cut_point_search_that_goes_back_and_forth_still_settles(tmp_path: Path) -> None:
    specs = [
        _cas("2025-02-26", ("11111111", 16), ("22222222", 0)),
        _book([("2025-04-01", "buy", 18), ("2025-04-07", "sell", 5), ("2025-04-10", "buy", 3)]),
        _cas("2025-04-04", ("11111111", 18)),
        _cas("2025-04-13", ("22222222", 16)),
    ]
    cfg, conn = setup(tmp_path)
    for spec in specs:
        import_file(conn, cfg, spec)
    ledger = load_ledger(conn)
    openings = {
        (e.trade_date, abs(e.quantity)) for e in ledger.events if e.event_type == "OPENING_LOT"
    }
    assert openings == {
        (date(2025, 2, 26), Decimal(16)),
        (date(2025, 4, 4), Decimal(0)),
        (date(2025, 4, 13), Decimal(0)),
    }
    assert holdings_units(conn) == 32
    conn.close()
