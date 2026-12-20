"""Fourth review round for PR #122 (fix122d): expected numbers in every import order."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from casparser.enums import CASFileType, FileType, TransactionType
from casparser.types import (
    CASData,
    DematAccount,
    DematOwner,
    Folio,
    InvestorInfo,
    MutualFund,
    NSDLCASData,
    Scheme,
    SchemeValuation,
    StatementPeriod,
    TransactionData,
)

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
    summary_cas_model,
    zerodha_file,
)

D = Decimal
TCS = "INE467B01029"
MF_NAME = "Parag Parikh Flexi Cap Fund - Direct Plan - Growth"


def cas_spec(raw_id: str, model) -> dict:
    return {"raw": f"%PDF-1.4 {raw_id}".encode(), "name": raw_id + ".pdf", "cas": model}


def _units(snap: dict, isin: str) -> Decimal:
    return sum((D(h[1]) for h in snap["holdings"] if h[0] == isin), D("0"))


def _holding(snap: dict, isin: str) -> tuple:
    rows = [h for h in snap["holdings"] if h[0] == isin]
    assert len(rows) == 1, rows
    return rows[0]


def _reconcile_rows(snap: dict, isin: str) -> list[tuple]:
    return [r for r in snap["reconcile"] if r[1] == isin]


def _udiff_row(bo: str, day: str, qty: int, side: str, narration: str) -> bytes:
    return (
        f'"BO ID","{bo}"\n"PAN","{PAN}"\n\n'
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit",'
        '"Quantity","Current Balance","Counter Party BO ID","Description"\n'
        f'"{day}","S1","{HDFC}","HDFC BANK LTD EQ","{side}","{qty}.000","0.000",'
        f'"1208160000000000","{narration}"\n'
    ).encode()


def _mf_numberless_cas(statement_date: str, units: int, nav: int = 10) -> NSDLCASData:
    mf = MutualFund(
        name=MF_NAME,
        isin=SUMMARY_ISIN,
        amfi="122639",
        type="Equity Scheme",
        balance=D(units),
        nav=D(nav),
        value=D(units) * D(nav),
    )
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": statement_date}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Mutual Fund Folios",
                type="Mutual Fund Folios",
                dp_id="",
                client_id="",
                folios=1,
                balance=D(units) * D(nav),
                owners=[DematOwner(name="Aarav Sharma", PAN=PAN)],
                equities=[],
                mutual_funds=[mf],
                bonds=[],
            )
        ],
    )


def _detailed_cas(
    statement_date: str,
    folio: str,
    transactions: list[tuple[str, TransactionType, int, int, int]],
    *,
    close: int,
    nav: int = 10,
    cost: int | None = None,
) -> CASData:
    txns = []
    running = D("0")
    for day, txn_type, qty, amount, tx_nav in transactions:
        running += D(qty)
        txns.append(
            TransactionData(
                date=date.fromisoformat(day),
                description=txn_type.name.title(),
                amount=D(amount),
                units=D(qty),
                nav=D(tx_nav),
                balance=running,
                type=txn_type,
            )
        )
    scheme = Scheme(
        scheme=MF_NAME,
        rta_code="PP001",
        rta="CAMS",
        isin=SUMMARY_ISIN,
        amfi="122639",
        open=D("0"),
        close=D(close),
        close_calculated=D(close),
        valuation=SchemeValuation(
            date=statement_date,
            nav=D(nav),
            cost=D(cost if cost is not None else close * nav),
            value=D(close) * D(nav),
        ),
        transactions=txns,
    )
    return CASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": statement_date}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        cas_type=CASFileType.DETAILED,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio=folio,
                amc="PPFAS Mutual Fund",
                name="Aarav Sharma",
                PAN=PAN,
                schemes=[scheme],
            )
        ],
    )


# --------------------------------------------------------------------------------------
# Point 1: a statement also says what a demat no longer holds
# --------------------------------------------------------------------------------------


def test_share_moved_completely_to_another_demat_is_counted_once(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [("HDFCBANK", HDFC, "2025-01-10", "buy", "26", "132.00", "T1")]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-jan",
            demat_cas_model(
                "2025-01-31",
                [
                    {
                        "client_id": "11111111",
                        "equities": [
                            (HDFC, "HDFC Bank Ltd", 26, 140),
                            (INFY, "Infosys Ltd", 5, 1500),
                        ],
                    }
                ],
            ),
        ),
        cas_spec(
            "cas-jun",
            demat_cas_model(
                "2025-06-30",
                [
                    {
                        "client_id": "11111111",
                        "equities": [(INFY, "Infosys Ltd", 5, 1600)],
                    },
                    {
                        "client_id": "22222222",
                        "equities": [(HDFC, "HDFC Bank Ltd", 26, 1800)],
                    },
                ],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    h = _holding(first, HDFC)
    assert D(h[1]) == 26
    assert h[3] is True
    assert D(h[2]) == D("3432")
    assert all(r[6] == "match" for r in _reconcile_rows(first, HDFC))


def test_full_move_between_two_statements_without_tradebook_is_100(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
            ),
        ),
        cas_spec(
            "cas-jun",
            demat_cas_model(
                "2025-06-30",
                [
                    {"client_id": "11111111", "equities": []},
                    {"client_id": "22222222", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]},
                ],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 100
    assert all(r[6] == "match" for r in _reconcile_rows(first, HDFC))


def test_review_b_infy_share_leaving_one_demat_is_100(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [
                    {
                        "client_id": "11111111",
                        "equities": [
                            (INFY, "Infosys Ltd", 100, 1500),
                            (TCS, "TCS Ltd", 10, 3500),
                        ],
                    },
                    {"client_id": "22222222", "equities": [(TCS, "TCS Ltd", 5, 3500)]},
                ],
            ),
        ),
        cas_spec(
            "cas-aug",
            demat_cas_model(
                "2025-08-31",
                [
                    {"client_id": "11111111", "equities": [(TCS, "TCS Ltd", 10, 3600)]},
                    {
                        "client_id": "22222222",
                        "equities": [
                            (TCS, "TCS Ltd", 5, 3600),
                            (INFY, "Infosys Ltd", 100, 1600),
                        ],
                    },
                ],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, INFY) == 100
    assert _units(first, TCS) == 15
    assert all(r[6] == "match" for r in _reconcile_rows(first, INFY))


def test_share_dropped_from_demat_list_without_sale_stays_and_shows_mismatch(
    tmp_path: Path,
) -> None:
    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
            ),
        ),
        cas_spec(
            "cas-jun",
            demat_cas_model(
                "2025-06-30",
                [{"client_id": "11111111", "equities": []}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 100
    rows = _reconcile_rows(first, HDFC)
    assert rows and any(r[6] == "mismatch" and D(r[3]) == 0 and D(r[4]) == 100 for r in rows)


def test_demat_with_older_balance_missing_from_later_cas_is_not_a_match(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "cas-mar",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
            ),
        ),
        cas_spec(
            "cas-jun",
            demat_cas_model(
                "2025-06-30",
                [{"client_id": "22222222", "equities": [(HDFC, "HDFC Bank Ltd", 50, 100)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    rows = _reconcile_rows(first, HDFC)
    assert rows
    assert all(r[6] != "match" for r in rows), rows
    assert any("isn't in" in (r[7] or "") and "later statement" in (r[7] or "") for r in rows), rows


# --------------------------------------------------------------------------------------
# Point 2: trades that haven't settled by the statement date
# --------------------------------------------------------------------------------------


def test_friday_sale_after_sunday_statement_is_zero_and_matches(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [
                    ("HDFCBANK", HDFC, "2025-01-06", "buy", "50", "100.00", "B1"),
                    ("HDFCBANK", HDFC, "2025-08-29", "sell", "50", "110.00", "S1"),
                ]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-sun",
            demat_cas_model(
                "2025-08-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 50, 110)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 0
    assert first["reconcile"] and all(r[6] == "match" for r in first["reconcile"])


def test_friday_sale_after_sunday_statement_without_purchase_has_unknown_cost(
    tmp_path: Path,
) -> None:
    from chavanni.core.ledger.engine import load_ledger, replay_lots

    specs = [
        {
            "raw": zerodha_file(
                [("HDFCBANK", HDFC, "2025-08-29", "sell", "50", "110.00", "S1")]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-sun",
            demat_cas_model(
                "2025-08-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 50, 110)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 0
    cfg, conn = setup(tmp_path / "check")
    for spec in specs:
        import_file(conn, cfg, spec)
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    closed = [m for m in rep.closed_matches if m.sell_event_type == "SELL"]
    assert len(closed) == 1 and closed[0].units == 50 and closed[0].cost_known is False
    conn.close()


def test_friday_buy_after_sunday_statement_is_60(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [
                    ("HDFCBANK", HDFC, "2025-01-06", "buy", "50", "100.00", "B1"),
                    ("HDFCBANK", HDFC, "2025-08-29", "buy", "10", "110.00", "B2"),
                ]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-sun",
            demat_cas_model(
                "2025-08-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 50, 110)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 60
    assert all(r[6] == "match" for r in first["reconcile"])


def test_monday_holiday_friday_trade_statement_uses_earlier_cut(tmp_path: Path) -> None:
    sell_specs = [
        {
            "raw": zerodha_file(
                [
                    ("HDFCBANK", HDFC, "2025-01-06", "buy", "50", "100.00", "B1"),
                    ("HDFCBANK", HDFC, "2025-03-28", "sell", "50", "110.00", "S1"),
                ]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-holiday",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 50, 110)]}],
            ),
        ),
    ]
    sell = assert_all_same(run_every_order(tmp_path / "sell", sell_specs))
    assert _units(sell, HDFC) == 0
    # The units are right, but 50 older shares in no file would give the same statement.
    assert [r[6] for r in sell["reconcile"]] == ["can't compare"]

    buy_specs = [
        {
            "raw": zerodha_file(
                [
                    ("HDFCBANK", HDFC, "2025-01-06", "buy", "50", "100.00", "B1"),
                    ("HDFCBANK", HDFC, "2025-03-28", "buy", "10", "110.00", "B2"),
                ]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-holiday",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 50, 110)]}],
            ),
        ),
    ]
    buy = assert_all_same(run_every_order(tmp_path / "buy", buy_specs))
    assert _units(buy, HDFC) == 60
    assert all(r[6] == "match" for r in buy["reconcile"])


def test_sunday_statement_with_cdsl_debit_row_on_monday_is_zero(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [
                    ("HDFCBANK", HDFC, "2025-01-06", "buy", "50", "100.00", "B1"),
                    ("HDFCBANK", HDFC, "2025-08-29", "sell", "50", "110.00", "S1"),
                ]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-sun",
            demat_cas_model(
                "2025-08-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 50, 110)]}],
            ),
        ),
        {
            # The debit belongs to the same demat as the statement (issue #183: another
            # demat's broker units must not explain this statement).
            "raw": _udiff_row("1208160011111111", "01-09-2025", 50, "DR", "Market Sale"),
            "name": "cdsl.csv",
        },
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 0
    assert first["reconcile"] and all(r[6] == "match" for r in first["reconcile"])


def test_t_plus_two_2021_trade_is_unsettled_on_statement_date(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [
                    ("HDFCBANK", HDFC, "2021-01-04", "buy", "50", "100.00", "B1"),
                    ("HDFCBANK", HDFC, "2021-01-27", "sell", "50", "110.00", "S1"),
                ]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-2021",
            demat_cas_model(
                "2021-01-28",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 50, 110)]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 0
    assert all(r[6] == "match" for r in first["reconcile"])


# --------------------------------------------------------------------------------------
# Point 3: folios, no joining at import
# --------------------------------------------------------------------------------------


def test_short_folio_and_two_suffix_folios_are_100_in_every_order(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "short-mar",
            summary_cas_model(
                "2025-03-31",
                [{"folio": "12345678", "schemes": [{"close": 100, "cost": 8000}]}],
            ),
        ),
        cas_spec(
            "full-jun",
            summary_cas_model(
                "2025-06-30",
                [
                    {"folio": "12345678/90", "schemes": [{"close": 60, "cost": 4800}]},
                    {"folio": "12345678/91", "schemes": [{"close": 40, "cost": 3200}]},
                ],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, SUMMARY_ISIN) == 100


def test_three_folio_files_in_different_months_are_100(tmp_path: Path) -> None:
    specs = [
        cas_spec(
            "full90-mar",
            summary_cas_model(
                "2025-03-31",
                [{"folio": "12345678/90", "schemes": [{"close": 60, "cost": 4800}]}],
            ),
        ),
        cas_spec(
            "short-apr",
            summary_cas_model(
                "2025-04-30",
                [{"folio": "12345678", "schemes": [{"close": 100, "cost": 8000}]}],
            ),
        ),
        cas_spec(
            "full91-may",
            summary_cas_model(
                "2025-05-31",
                [{"folio": "12345678/91", "schemes": [{"close": 40, "cost": 3200}]}],
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, SUMMARY_ISIN) == 100


def test_covering_folios_duplicate_same_transaction_in_every_order(tmp_path: Path) -> None:
    tx = [("2025-01-10", TransactionType.PURCHASE, 10, 1000, 100)]
    specs = [
        cas_spec(
            "short-detailed",
            _detailed_cas("2025-03-31", "12345678", tx, close=10, nav=100, cost=1000),
        ),
        cas_spec(
            "full-detailed",
            _detailed_cas("2025-03-31", "12345678/90", tx, close=10, nav=100, cost=1000),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, SUMMARY_ISIN) == 10

    cfg, conn = setup(tmp_path / "preview")
    import_file(conn, cfg, specs[0])
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
        return_value=specs[1]["cas"],
    ):
        from chavanni.core.ingest.pipeline import preview_import

        prev = preview_import(conn, specs[1]["raw"], specs[1]["name"])
    rows = [d for d in prev.diff_events if d.event_type == "BUY"]
    assert len(rows) == 1 and rows[0].status == "duplicate", rows
    conn.close()


def test_redemption_in_more_exact_folio_uses_covering_folio_lots(tmp_path: Path) -> None:
    from chavanni.core.ledger.engine import load_ledger, replay_lots

    specs = [
        cas_spec("numberless-mar", mf_pseudo_cas("2025-03-31", None, 150, cost=12000)),
        cas_spec(
            "detailed-apr",
            _detailed_cas(
                "2025-04-30",
                "12345678/90",
                [("2025-04-15", TransactionType.REDEMPTION, -30, -3000, 100)],
                close=0,
                nav=100,
                cost=0,
            ),
        ),
    ]
    # The redemption consumes lots from the less exact folio that covers it.
    for idx, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / f"red_{idx}")
        ids = {}
        for i in order:
            _, res = import_file(conn, cfg, specs[i])
            ids[i] = res.import_file_id
        assert holdings_units(conn, SUMMARY_ISIN) == 120
        ledger = load_ledger(conn)
        rep = replay_lots(ledger)
        closed = [
            m for m in rep.closed_matches if m.sell_event_type in ("REDEMPTION", "SELL")
        ]
        assert len(closed) == 1 and closed[0].units == 30
        # Undo and re-import both files.
        for i in order:
            from chavanni.core.ingest.pipeline import reverse_import

            reverse_import(conn, ids[i])
            _, res = import_file(conn, cfg, specs[i])
            ids[i] = res.import_file_id
        assert holdings_units(conn, SUMMARY_ISIN) == 120
        conn.close()


# --------------------------------------------------------------------------------------
# Point 4: a balance is never a copy of a purchase
# --------------------------------------------------------------------------------------


def test_cas_balance_and_purchase_are_not_cross_source_conflicts(tmp_path: Path) -> None:
    specs = [
        cas_spec("balance-mar", _mf_numberless_cas("2025-03-31", 100, nav=10)),
        cas_spec(
            "detailed-apr",
            _detailed_cas(
                "2025-04-30",
                "12345678/90",
                [
                    ("2025-01-31", TransactionType.PURCHASE, 60, 600, 10),
                    ("2025-03-31", TransactionType.PURCHASE, 40, 400, 10),
                    ("2025-04-02", TransactionType.PURCHASE, 100, 1000, 10),
                ],
                close=200,
                nav=10,
                cost=2000,
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    h = _holding(first, SUMMARY_ISIN)
    assert D(h[1]) == 200
    assert h[3] is True
    assert D(h[2]) == 2000


def test_cas_balance_and_purchase_variant_is_never_conflict(tmp_path: Path) -> None:
    specs = [
        cas_spec("balance-mar", _mf_numberless_cas("2025-03-31", 100, nav=10)),
        cas_spec(
            "detailed-apr",
            _detailed_cas(
                "2025-04-30",
                "12345678/90",
                [
                    ("2025-01-31", TransactionType.PURCHASE, 0.5, 5, 10),
                    ("2025-03-31", TransactionType.PURCHASE, 99.5, 995, 10),
                    ("2025-04-02", TransactionType.PURCHASE, 100, 1000, 10),
                ],
                close=200,
                nav=10,
                cost=2000,
            ),
        ),
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, SUMMARY_ISIN) == 200


def test_demat_balance_and_price_matching_purchase_are_both_kept(tmp_path: Path) -> None:
    from chavanni.core.ledger.engine import load_ledger, replay_lots

    specs = [
        cas_spec(
            "cas-a",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 10, 100)]}],
            ),
        ),
        {
            "raw": zerodha_file(
                [("HDFCBANK", HDFC, "2025-04-01", "buy", "10", "100.00", "B1")]
            ),
            "name": "z.csv",
        },
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 20
    cfg, conn = setup(tmp_path / "lots")
    for spec in specs:
        import_file(conn, cfg, spec)
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    buys = [lot for lot in rep.open_lots if lot.event_type == "BUY"]
    assert len(buys) == 1 and buys[0].remaining_units == 10 and buys[0].cost_known is True
    conn.close()


# --------------------------------------------------------------------------------------
# Point 5: texts, amounts, badges
# --------------------------------------------------------------------------------------


def test_zero_and_partial_statement_rows_show_right_badge_and_amount(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from chavanni.core.ingest.pipeline import commit_import, preview_import
    from chavanni.core.ledger.engine import load_ledger
    from chavanni.web.app import create_app
    from chavanni.web.auth import create_session, session_cookie_name

    cfg, conn = setup(tmp_path / "partial")
    import_file(
        conn,
        cfg,
        {
            "raw": zerodha_file(
                [("HDFCBANK", HDFC, "2025-03-01", "buy", "60", "100.00", "B1")]
            ),
            "name": "z.csv",
        },
    )
    cas = demat_cas_model(
        "2025-03-31",
        [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
    )
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas
    ):
        prev = preview_import(conn, b"%PDF-1.4 partial", "cas.pdf")
    row = next(d for d in prev.diff_events if d.event_type == "OPENING_LOT")
    assert row.quantity == 40
    assert row.amount == D("4000")
    assert "Duplicate balance" not in row.reason
    assert row.status == "new"
    import_file(conn, cfg, cas_spec("partial", cas))
    ledger = load_ledger(conn)
    opening_id = next(e.id for e in ledger.events if e.event_type == "OPENING_LOT")
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    events = client.get("/api/events?limit=5000").json()
    api_ev = next(e for e in events if e["id"] == opening_id)
    assert D(api_ev["quantity"]) == 40
    assert D(api_ev["amount"]) == D("4000")
    conn.close()

    cfg2, conn2 = setup(tmp_path / "zero")
    import_file(
        conn2,
        cfg2,
        {
            "raw": zerodha_file(
                [("HDFCBANK", HDFC, "2025-03-01", "buy", "100", "100.00", "B1")]
            ),
            "name": "z.csv",
        },
    )
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas
    ):
        prev2 = preview_import(conn2, b"%PDF-1.4 zero", "cas.pdf")
    row2 = next(d for d in prev2.diff_events if d.event_type == "OPENING_LOT")
    assert row2.quantity == 0
    assert row2.amount == 0
    assert "Duplicate balance" not in row2.reason
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas
    ):
        prev2 = preview_import(conn2, b"%PDF-1.4 zero2", "cas.pdf")
        commit_import(
            conn2,
            cfg2,
            prev2,
            b"%PDF-1.4 zero2",
            pan_confirmations={u.account_key: PAN for u in prev2.unconfirmed_accounts},
        )
    ledger2 = load_ledger(conn2)
    opening2 = next(e for e in ledger2.events if e.event_type == "OPENING_LOT")
    sess2 = create_session(conn2, scope="full")
    client2 = TestClient(create_app(cfg2), base_url="https://localhost")
    client2.cookies.set(session_cookie_name(cfg2), sess2.session_id)
    events2 = client2.get("/api/events?limit=5000").json()
    api_ev2 = next(e for e in events2 if e["id"] == opening2.id)
    assert D(api_ev2["quantity"]) == 0
    assert D(api_ev2["amount"]) == 0
    conn2.close()


def test_cas_warnings_do_not_say_snapshots_only(tmp_path: Path) -> None:
    from chavanni.core.ingest.pipeline import preview_import

    cfg, conn = setup(tmp_path)
    demat = demat_cas_model(
        "2025-03-31",
        [{"client_id": "11111111", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
    )
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=demat
    ):
        prev = preview_import(conn, b"%PDF-1.4 demat", "demat.pdf")
    assert not any("update Reconcile snapshots only" in w for w in prev.warnings), prev.warnings
    summary = summary_cas_model(
        "2025-03-31",
        [{"folio": "12345678/90", "schemes": [{"close": 100, "cost": 8000}]}],
    )
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=summary
    ):
        prev2 = preview_import(conn, b"%PDF-1.4 summary", "summary.pdf")
    assert not any("update Reconcile snapshots only" in w for w in prev2.warnings), prev2.warnings
    conn.close()


def test_preview_holding_change_sentences_are_clear() -> None:
    from chavanni.core.ingest.pipeline.preview import _change_sentence, _delta_words

    assert _change_sentence(D(0), D(0)) == "Holdings unchanged."
    assert "Holdings:" not in _change_sentence(D(30), D(30))
    assert _delta_words(D(30)) in _change_sentence(D(30), D(30))
    assert "leaves holdings unchanged" in _delta_words(D(0))


def test_random_holidays_full_moves_and_zero_lists_against_truth(tmp_path: Path) -> None:
    """Seeded truth: trades settle next weekday plus hidden holidays; full demat move; zero lists."""
    import random

    from chavanni.core.ingest.pipeline import reverse_import
    from chavanni.core.ledger.engine import compute_reconcile, load_ledger

    for seed in range(8):
        rng = random.Random(84000 + seed)
        holidays = {"2025-03-31", "2025-04-18", "2025-05-19", "2025-06-16"}
        holidays = {
            day for day in holidays if date.fromisoformat(day).weekday() < 5 and rng.random() < 0.7
        }
        holiday_dates = {date.fromisoformat(day) for day in holidays}

        def settle(trade_day: date, _holidays=frozenset(holiday_dates)) -> date:
            d = trade_day
            remaining = 1
            while remaining:
                d += date.resolution
                if d.weekday() < 5 and d not in _holidays:
                    remaining -= 1
            return d

        trade_days = [
            "2025-01-10",
            "2025-02-10",
            "2025-03-28",
            "2025-04-15",
            "2025-05-16",
            "2025-06-13",
        ]
        statement_days = [
            "2025-02-28",
            "2025-03-31",
            "2025-04-30",
            "2025-05-31",
            "2025-06-30",
        ]
        trades: list[tuple[str, str, int]] = []
        for _i, day in enumerate(trade_days):
            qty = rng.randint(2, 12)
            if day == "2025-01-10":
                qty = rng.randint(6, 12)
            trades.append((day, "buy", qty))
            if day == "2025-04-15":
                trades.append((day, "sell", rng.randint(1, 5)))
        move_day = "2025-04-20"

        # Truth: a full move A -> B on 20 Apr; settlements skip weekends and hidden holidays.
        dem = {"A": 0, "B": 0}
        pending: list[tuple[date, str, int]] = []
        by_day: dict[str, list[tuple[str, int]]] = {}
        for day, side, qty in trades:
            by_day.setdefault(day, []).append((side, qty))
            pending.append((settle(date.fromisoformat(day)), side, qty))
        pending.sort()
        pending_idx = 0
        statements: dict[str, tuple[int, int]] = {}
        total_truth = 0
        start = date(2025, 1, 1)
        end = date(2025, 6, 30)
        day = start
        while day <= end:
            day_s = day.isoformat()
            while pending_idx < len(pending) and pending[pending_idx][0] == day:
                _, side, qty = pending[pending_idx]
                pending_idx += 1
                if side == "buy":
                    dem["A"] += qty
                else:
                    take_a = min(dem["A"], qty)
                    dem["A"] -= take_a
                    dem["B"] -= qty - take_a
            if day_s == move_day and dem["A"] > 0:
                dem["B"] += dem["A"]
                dem["A"] = 0
            for side, qty in by_day.get(day_s, []):
                total_truth += qty if side == "buy" else -qty
            if day_s in statement_days:
                statements[day_s] = (dem["A"], dem["B"])
            day += date.resolution

        specs: list[dict] = []
        tb_rows = []
        for i, (day, side, qty) in enumerate(trades):
            tb_rows.append(
                ("HDFCBANK", HDFC, day, side, str(qty), "100.00", f"T{i}")
            )
        specs.append({"raw": zerodha_file(tb_rows), "name": "tradebook.csv"})
        for idx, day in enumerate(statement_days):
            a_qty, b_qty = statements[day]
            # Both demats are listed even when they hold none (empty equities completes the list).
            specs.append(
                cas_spec(
                    f"cas-{idx}",
                    demat_cas_model(
                        day,
                        [
                            {
                                "client_id": "11111111",
                                "equities": [(HDFC, "HDFC Bank Ltd", a_qty, 100)]
                                if a_qty
                                else [],
                            },
                            {
                                "client_id": "22222222",
                                "equities": [(HDFC, "HDFC Bank Ltd", b_qty, 100)]
                                if b_qty
                                else [],
                            },
                        ],
                    ),
                )
            )
        rng.shuffle(specs)
        cfg, conn = setup(tmp_path / f"rand_hol_{seed}")
        file_ids = []
        for spec in specs:
            _, res = import_file(conn, cfg, spec)
            file_ids.append(res.import_file_id)
        assert holdings_units(conn, HDFC) == D(total_truth), (
            seed,
            holidays,
            trades,
            statements,
            total_truth,
            holdings_units(conn, HDFC),
        )
        rows = compute_reconcile(load_ledger(conn))
        assert rows and all(r.status == "match" for r in rows), (seed, rows)
        # Undo and re-import each file in the same order.
        for idx in range(len(file_ids)):
            reverse_import(conn, file_ids[idx])
            _, res = import_file(conn, cfg, specs[idx])
            file_ids[idx] = res.import_file_id
            assert holdings_units(conn, HDFC) == D(total_truth), (seed, idx, trades, statements)
        conn.close()


def test_statement_quantity_is_taken_back_by_depository_rows_before_cut(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [
                    ("HDFCBANK", HDFC, "2025-01-06", "buy", "50", "100.00", "B1"),
                    ("HDFCBANK", HDFC, "2025-08-29", "buy", "10", "110.00", "B2"),
                ]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "cas-sun",
            demat_cas_model(
                "2025-08-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 60, 110)]}],
            ),
        ),
        {
            "raw": _udiff_row("1208160012345678", "30-08-2025", 10, "CR", "Off-Market Transfer"),
            "name": "cdsl.csv",
        },
    ]
    first = assert_all_same(run_every_order(tmp_path, specs))
    assert _units(first, HDFC) == 70
    assert first["reconcile"] and all(r[6] == "match" for r in first["reconcile"])
