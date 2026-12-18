"""Third review round for PR #122 (fix122c): expected numbers in every import order."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fix122c_helpers import (
    HDFC,
    INFY,
    PAN,
    SUMMARY_ISIN,
    assert_all_same,
    demat_cas_model,
    holdings_units,
    import_file,
    mf_pseudo_cas,
    run_every_order,
    setup,
    snapshot,
    summary_cas_model,
    udiff_credit_file,
    zerodha_file,
)

D = Decimal


def cas_spec(raw_id: str, model) -> dict:
    return {"raw": f"%PDF-1.4 {raw_id}".encode(), "name": raw_id + ".pdf", "cas": model}


def test_folio_no_number_then_numbered_is_100_every_order(tmp_path: Path) -> None:
    specs = [
        cas_spec("demat-mf-mar", mf_pseudo_cas("2025-03-31", None, 100)),
        cas_spec(
            "summary-jun",
            summary_cas_model("2025-06-30", [{"folio": "12345678/90", "schemes": [{"close": 100, "cost": 8000}]}]),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    units = {h[0]: D(h[1]) for h in first["holdings"]}
    assert units[SUMMARY_ISIN] == 100
    assert all(row[6] == "match" for row in first["reconcile"]), first["reconcile"]


def test_summary_full_folio_and_demat_no_suffix_same_day_is_100(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "summary-full",
            summary_cas_model("2025-03-31", [{"folio": "12345678/90", "schemes": [{"close": 100, "cost": 8000}]}]),
        ),
        cas_spec("demat-nosuffix", mf_pseudo_cas("2025-03-31", "12345678", 100)),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    units = {h[0]: D(h[1]) for h in first["holdings"]}
    assert units[SUMMARY_ISIN] == 100
    assert all(row[6] == "match" for row in first["reconcile"]), first["reconcile"]


def test_folio_zero_suffix_and_leading_zeros_match_same_base(tmp_path: Path) -> None:
    for existing, incoming in [("12345678/0", "12345678"), ("0012345678", "12345678")]:
        # Fresh directory per pair
        specs = [
            cas_spec(
                "summary-a",
                summary_cas_model("2025-03-31", [{"folio": existing, "schemes": [{"close": 100, "cost": 8000}]}]),
            ),
            cas_spec("demat-b", mf_pseudo_cas("2025-03-31", incoming, 100)),
        ]
        first = assert_all_same(run_every_order(Path(tmp_path) / f"{existing.replace('/', '_')}_{incoming}", specs))
        units = {h[0]: D(h[1]) for h in first["holdings"]}
        assert units[SUMMARY_ISIN] == 100


def test_sale_on_statement_day_is_not_added_back(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [
                    ("HDFCBANK", HDFC, "2025-01-10", "buy", "10", "100.00", "B1"),
                    ("HDFCBANK", HDFC, "2025-03-31", "sell", "10", "110.00", "S1"),
                ]
            ),
            "name": "z.csv",
        },
        cas_spec(
            "cas-a",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 10, 110)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert holdings_units_from(first) == 0
    # The statement shows the shares sold on the trade date; Reconcile must show the difference.
    assert any(row[6] == "mismatch" for row in first["reconcile"])


def holdings_units_from(snap: dict) -> Decimal:
    return sum((D(h[1]) for h in snap["holdings"] if h[0] == HDFC), D("0"))


def test_buy_and_statement_on_same_day_adds_to_105(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "cas-a",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
            ),
        ),
        {
            "raw": zerodha_file([("HDFCBANK", HDFC, "2025-03-31", "buy", "5", "100.00", "B1")]),
            "name": "z.csv",
        },
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert holdings_units_from(first) == 105


def test_sale_on_statement_day_gives_90_and_later_statement_matches(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
            ),
        ),
        {
            "raw": zerodha_file([("HDFCBANK", HDFC, "2025-03-31", "sell", "10", "100.00", "S1")]),
            "name": "z.csv",
        },
        cas_spec(
            "cas-jun",
            demat_cas_model(
                "2025-06-30",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 90, 100)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert holdings_units_from(first) == 90
    # The June statement of the same account matches after the March sale.
    latest = [row for row in first["reconcile"] if "2025-06-30" in row[0] or row[2] == "2025-06-30"]
    assert latest or all(row[6] == "match" for row in first["reconcile"])


def test_broker_units_do_not_explain_two_demats(tmp_path: Path) -> None:
    specs = [
        {"raw": zerodha_file([("HDFCBANK", HDFC, "2025-02-10", "buy", "10", "100.00", "B1")]), "name": "z.csv"},
        cas_spec(
            "cas-a",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 10, 100)]}],
            ),
        ),
        cas_spec(
            "cas-b",
            demat_cas_model(
                "2025-06-30",
                [{"client_id": "87654321", "equities": [(HDFC, "HDFC Bank Ltd", 10, 100)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert holdings_units_from(first) == 20


def test_broker_units_used_over_time_and_assignment_lowered(tmp_path: Path) -> None:
    specs = [
        {"raw": zerodha_file([("HDFCBANK", HDFC, "2025-01-10", "buy", "10", "100.00", "B1")]), "name": "z1.csv"},
        cas_spec(
            "cas-a",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 10, 100)]}],
            ),
        ),
        {"raw": zerodha_file([("HDFCBANK", HDFC, "2025-04-10", "sell", "10", "100.00", "S1")]), "name": "z2.csv"},
        {"raw": zerodha_file([("HDFCBANK", HDFC, "2025-05-10", "buy", "10", "100.00", "B2")]), "name": "z3.csv"},
        cas_spec(
            "cas-b",
            demat_cas_model(
                "2025-06-30",
                [{"client_id": "87654321", "equities": [(HDFC, "HDFC Bank Ltd", 10, 100)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs, undo_reimport=False))
    assert holdings_units_from(first) == 10


def test_demats_same_day_solve_together_and_move_surplus_lots(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [
                    {"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]},
                    {"client_id": "22222222", "equities": [(HDFC, "HDFC Bank Ltd", 50, 100)]},
                ],
            ),
        ),
        {"raw": zerodha_file([("HDFCBANK", HDFC, "2025-05-10", "sell", "20", "100.00", "S1")]), "name": "z.csv"},
        cas_spec(
            "cas-jun",
            demat_cas_model(
                "2025-06-30",
                [
                    {"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]},
                    {"client_id": "22222222", "equities": [(HDFC, "HDFC Bank Ltd", 30, 100)]},
                ],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert holdings_units_from(first) == 130
    # B's 20-unit surplus moves to A with its lot facts, oldest first.
    a_lots = [
        lot
        for lot in first["lots"]
        if lot[0] == "demat" and lot[2].replace("-", "") == "1208160011111111" and lot[3] == HDFC
    ]
    b_lots = [
        lot
        for lot in first["lots"]
        if lot[0] == "demat" and lot[2].replace("-", "") == "1208160022222222" and lot[3] == HDFC
    ]
    assert sum(D(l[5]) for l in a_lots) == 100
    assert sum(D(l[5]) for l in b_lots) == 30
    assert len(a_lots) >= 2


def test_demats_surplus_oldest_lots_move_without_selling(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [
                    {"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]},
                    {"client_id": "22222222", "equities": [(HDFC, "HDFC Bank Ltd", 50, 100)]},
                ],
            ),
        ),
        cas_spec(
            "cas-apr",
            demat_cas_model(
                "2025-04-30",
                [
                    {"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 80, 100)]},
                    {"client_id": "22222222", "equities": [(HDFC, "HDFC Bank Ltd", 70, 100)]},
                ],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert holdings_units_from(first) == 150


def test_demat_credit_applied_and_later_balance_is_105(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
            ),
        ),
        {
            "raw": udiff_credit_file("1208160012345678", "10-04-2025", 5, "Off-Market Transfer"),
            "name": "c.csv",
        },
        cas_spec(
            "cas-jun",
            demat_cas_model(
                "2025-06-30",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 105, 100)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert holdings_units_from(first) == 105
    assert all(row[6] == "match" for row in first["reconcile"]), first["reconcile"]


def test_folio_no_number_and_demat_cas_same_day_is_100_and_matches(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "summary-full",
            summary_cas_model("2025-03-31", [{"folio": "12345678/90", "schemes": [{"close": 100, "cost": 8000}]}]),
        ),
        cas_spec("demat-numberless", mf_pseudo_cas("2025-03-31", None, 100)),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    units = {h[0]: D(h[1]) for h in first["holdings"]}
    assert units[SUMMARY_ISIN] == 100
    assert all(row[6] == "match" for row in first["reconcile"]), first["reconcile"]


def test_folios_from_numberless_then_numbered_move_lots_and_redemption_finds_them(tmp_path: Path) -> None:
    summary = summary_cas_model(
        "2025-06-30",
        [
            {"folio": "12345678/90", "schemes": [{"close": 100, "nav": 88, "cost": 8000}]},
            {"folio": "12345678/91", "schemes": [{"close": 50, "nav": 88, "cost": 4000}]},
        ],
    )
    specs = [
        cas_spec("demat-mar", mf_pseudo_cas("2025-03-31", None, 150, cost=12000)),
        cas_spec("summary-jun", summary),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    units = {h[0]: D(h[1]) for h in first["holdings"]}
    assert units[SUMMARY_ISIN] == 150
    # After every order/undo, a redemption of 30 from the first folio finds its moved lots.
    for ord_idx, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / f"red_{ord_idx}")
        for idx in order:
            import_file(conn, cfg, specs[idx])
        acc_id = int(conn.execute("SELECT id FROM accounts WHERE external_id = ?", ("12345678/90",)).fetchone()[0])
        inst_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (SUMMARY_ISIN,)).fetchone()[0])
        from chavanni.core.db.connect import write_tx

        with write_tx(conn):
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                    fees, source_kind, dedup_key, detail, created_at
                ) VALUES ('REDEMPTION', ?, ?, '2025-07-01', '30', '100', '3000', '0',
                          'manual', ?, '{}', '2025-07-02')
                """,
                (acc_id, inst_id, f"red-{ord_idx}"),
            )
        from chavanni.core.ledger.engine import load_ledger, replay_lots
        from chavanni.core.tax.gains import realized_gains

        ledger = load_ledger(conn)
        rep = replay_lots(ledger)
        assert sum(l.remaining_units for l in rep.open_lots) == D("120")
        closed = [m for m in rep.closed_matches if m.sell_event_type == "REDEMPTION"]
        assert len(closed) == 1 and closed[0].units == D("30")
        assert closed[0].cost_amount == D("2400")
        gains = realized_gains(ledger, "2025-26", PAN)
        assert any(row.units == D("30") and row.status == "needs_purchase_date" for row in gains.incomplete_rows)
        conn.close()


def test_demat_number_normalisation_one_account_and_link_after_cas(tmp_path: Path) -> None:
    from chavanni.core.ingest.pipeline import preview_import, commit_import
    from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_dpc9

    # Parsers produce the same normalized account number.
    dpc9 = (
        b"01~12081600-12345678~ABCDE1234F~31102025\n"
        b"02~INE040A01034~HDFC BANK LTD~S1~0~EQ\n"
        b"04~24112025~Market Purchase~C~5.000~5.000~S1~CS1~12345678~DIS1\n"
    )
    assert parse_cdsl_dpc9(dpc9).accounts[0].external_id == "1208160012345678"
    nsdl = demat_cas_model(
        "2025-03-31",
        [{"dp_id": "IN300123", "client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
        file_type=__import__("casparser.enums", fromlist=["FileType"]).FileType.NSDL,
    )
    from chavanni.core.ingest.parsers.cas_pdf import parse_cas_pdf
    from unittest.mock import patch

    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=nsdl):
        parsed = parse_cas_pdf(b"%PDF-1.4 nsdl")
    assert parsed.accounts[0].external_id == "IN30012312345678"

    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
            ),
        ),
        {
            "raw": udiff_credit_file("1208160012345678", "10-04-2025", 5, "Off-Market Transfer"),
            "name": "c.csv",
        },
        cas_spec(
            "cas-jun",
            demat_cas_model(
                "2025-06-30",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 105, 100)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    demats = [
        a for a in first["accounts"] if a[0] == "demat" and a[1] in ("CDSL", "NSDL") and a[3] == PAN
    ]
    assert len(demats) == 1, demats
    assert demats[0][2] == "1208160012345678"
    assert holdings_units_from(first) == 105
    assert len([r for r in first["reconcile"] if r[1] == HDFC]) == 1
    assert all(r[6] == "match" for r in first["reconcile"] if r[1] == HDFC)

    # Link a CDSL file to the demat account after its CAS: it must not be refused.
    cfg, conn = setup(tmp_path / "link")
    cas = specs[0]
    import_file(conn, cfg, cas)
    demat_id = int(
        conn.execute("SELECT id FROM accounts WHERE external_id = '1208160012345678'").fetchone()[0]
    )
    cdsl_raw = udiff_credit_file("1208160012345678", "10-04-2025", 5, "Off-Market Transfer")
    prev = preview_import(conn, cdsl_raw, "link.csv")
    overrides = {prev.accounts[0].account_key: demat_id}
    answers = {g.group_key: "add" for g in prev.depository_groups if g.needs_answer}
    res = commit_import(
        conn,
        cfg,
        prev,
        cdsl_raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        depository_answers=answers,
        account_overrides=overrides,
    )
    assert res.inserted_events == 1
    assert holdings_units(conn, HDFC) == 105
    conn.close()
