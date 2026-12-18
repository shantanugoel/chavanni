"""Fifth review round for PR #122: statement balances never invent lots, CDSL rows date a
settlement only when they prove a holiday, and the cut-point search always settles."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import TransactionType

from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import compute_reconcile, load_ledger
from chavanni.core.ledger.mutations import delete_events
from chavanni.core.ledger_export import export_ledger_archive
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


def _ledger_of(folder: Path, specs: list[dict]):
    cfg, conn = setup(folder)
    for spec in specs:
        import_file(conn, cfg, spec)
    ledger = load_ledger(conn)
    conn.close()
    return ledger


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
        (row,) = compute_reconcile(load_ledger(conn))
        if order == (1, 0):
            assert row.status == "match"
        else:
            # The folio's purchase was skipped as a copy: it is counted in the broker account.
            assert row.status == "can't compare"
            assert "100 units less here" in row.note and "(100 units)" in row.note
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


# --- A sale counts as unsettled only if holidays alone can explain it -------------------------


@pytest.mark.parametrize(
    ("trades", "cdsl", "statement", "units"),
    [
        # Tuesday's sale and a Saturday statement: three weekdays would have to be holidays.
        ([("2025-09-01", "buy", 10), ("2025-09-16", "sell", 10)], [], ("2025-09-20", 10), 10),
        # Monday's sale and a Friday statement: four.
        ([("2025-09-01", "buy", 100), ("2025-09-15", "sell", 10)], [], ("2025-09-19", 100), 100),
        # One weekday, but the depository's own debit shows that Thursday's sale settled on Friday.
        (
            [("2025-09-01", "buy", 15), ("2025-09-18", "sell", 10)],
            [("19-09-2025", 10, "DR")],
            ("2025-09-20", 15),
            15,
        ),
    ],
)
def test_a_settled_sale_leaves_the_older_shares_in_holdings(
    tmp_path: Path, trades: list, cdsl: list, statement: tuple[str, int], units: int
) -> None:
    specs = [_book(trades), _cas(statement[0], ("12345678", statement[1]))]
    if cdsl:
        specs.append({"raw": _cdsl(cdsl), "name": "cdsl.csv"})
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == units
    ledger = _ledger_of(tmp_path / "again", specs)
    assert [r.status for r in compute_reconcile(ledger)] == ["match"]


def test_a_sale_that_may_not_have_settled_is_not_called_a_match(tmp_path: Path) -> None:
    """Sold on Thursday, statement of Saturday: either Friday was a holiday or 10 older shares are
    in no file. No file tells which, so Reconcile says what it assumed."""
    book = _book([("2025-09-01", "buy", 15), ("2025-09-18", "sell", 10)])
    specs = [book, _cas("2025-09-20", ("12345678", 15))]
    (row,) = compute_reconcile(_ledger_of(tmp_path / "one", specs))
    assert row.status == "can't compare"
    assert "2025-09-18" in row.note and "10 older units" in row.note

    # The next statement settles it, in both directions.
    holiday = _ledger_of(tmp_path / "two", [*specs, _cas("2025-10-20", ("12345678", 5))])
    assert [(r.status, r.computed_units) for r in compute_reconcile(holiday)] == [("match", 5)]
    older = _ledger_of(tmp_path / "three", [*specs, _cas("2025-10-20", ("12345678", 15))])
    assert [(r.status, r.computed_units) for r in compute_reconcile(older)] == [("match", 15)]


def test_a_purchase_held_back_by_a_holiday_is_still_a_match(tmp_path: Path) -> None:
    """A statement with fewer shares can't hide older ones, so nothing is left open."""
    book = _book([("2025-09-01", "buy", 15), ("2025-09-18", "buy", 10)])
    (row,) = compute_reconcile(
        _ledger_of(tmp_path, [book, _cas("2025-09-20", ("12345678", 15))])
    )
    assert (row.status, row.note) == ("match", "")


# --- Statements of two demats on different dates ----------------------------------------------


@pytest.mark.parametrize(
    ("trades", "statements", "units"),
    [
        # Both demats' shares come from the tradebook. The sale came out of the first demat, so
        # its older statement no longer keeps those units from the second one.
        (
            [("2025-04-07", "buy", 8), ("2025-04-18", "buy", 16), ("2025-05-05", "sell", 4)],
            [("2025-04-13", "11111111", 8), ("2025-05-13", "22222222", 16)],
            20,
        ),
        # The second statement is only compared after the first one has taken its units.
        (
            [
                ("2025-05-08", "buy", 23),
                ("2025-05-21", "buy", 18),
                ("2025-05-22", "buy", 2),
                ("2025-05-23", "buy", 15),
            ],
            [("2025-05-21", "22222222", 2), ("2025-05-23", "11111111", 23)],
            58,
        ),
    ],
)
def test_statements_of_two_demats_add_nothing_the_tradebook_has(
    tmp_path: Path, trades: list, statements: list, units: int
) -> None:
    specs = [_book(trades), *(_cas(day, (client, qty)) for day, client, qty in statements)]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == units


def test_the_ledger_archive_brings_the_statements_account_lists_back(tmp_path: Path) -> None:
    """Without the list, a share missing from a later statement would keep its old balance."""
    cfg, conn = setup(tmp_path / "from")
    for spec in (
        _cas("2025-04-30", ("11111111", 40), ("22222222", 0)),
        _cas("2025-05-31", ("11111111", 0), ("22222222", 40)),
    ):
        import_file(conn, cfg, spec)
    before = snapshot(conn)
    archive = export_ledger_archive(conn)
    rows = [tuple(r) for r in conn.execute("SELECT * FROM statement_account_lists ORDER BY id")]
    conn.close()
    assert len(rows) == 4

    new_cfg, new = setup(tmp_path / "to")
    commit_import(new, new_cfg, preview_import(new, archive, "ledger.zip"), archive)
    assert [tuple(r) for r in new.execute("SELECT * FROM statement_account_lists ORDER BY id")] == rows
    assert snapshot(new) == before
    new.close()


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("as_of", "20250531"),
        ("as_of", "2025-W22-6"),
        ("source_kind", ""),
        ("source_kind", "cas_cams"),
        ("complete", "2"),
        ("account_id", "999"),
        ("import_file_id", "999"),
    ],
)
def test_a_damaged_account_list_in_an_archive_is_refused(
    tmp_path: Path, column: str, value: str
) -> None:
    """A list the app ignores would silently count the moved shares twice."""
    cfg, conn = setup(tmp_path / "from")
    for spec in (
        _cas("2025-04-30", ("11111111", 40), ("22222222", 0)),
        _cas("2025-05-31", ("11111111", 0), ("22222222", 40)),
    ):
        import_file(conn, cfg, spec)
    archive = export_ledger_archive(conn)
    conn.close()
    name = "statement_account_lists.csv"
    damaged = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive)) as old, zipfile.ZipFile(damaged, "w") as new:
        for info in old.infolist():
            content = old.read(info.filename)
            if info.filename == name:
                rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
                rows[-1][rows[0].index(column)] = value
                out = io.StringIO()
                csv.writer(out).writerows(rows)
                content = out.getvalue().encode()
            new.writestr(info.filename, content)

    new_cfg, new_conn = setup(tmp_path / "to")
    before = list(new_conn.iterdump())
    with pytest.raises(IngestionError, match="statement"):
        prev = preview_import(new_conn, damaged.getvalue(), "ledger.zip")
        commit_import(new_conn, new_cfg, prev, damaged.getvalue())
    assert list(new_conn.iterdump()) == before
    new_conn.close()
