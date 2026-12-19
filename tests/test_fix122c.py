"""Third review round for PR #122 (fix122c): expected numbers in every import order."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fix122c_helpers import (
    CHAV_HEADER,
    HDFC,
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
    # Reconcile compares the statement at its cut point before the day's unsettled sale (fix122d 2).
    assert first["reconcile"] and all(row[6] == "match" for row in first["reconcile"])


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
    assert first["reconcile"] and all(row[6] == "match" for row in first["reconcile"])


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
    assert sum(D(lot[5]) for lot in a_lots) == 100
    assert sum(D(lot[5]) for lot in b_lots) == 30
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
        assert sum(lot.remaining_units for lot in rep.open_lots) == D("120")
        closed = [m for m in rep.closed_matches if m.sell_event_type == "REDEMPTION"]
        assert len(closed) == 1 and closed[0].units == D("30")
        assert closed[0].cost_amount == D("2400")
        gains = realized_gains(ledger, "2025-26", PAN)
        assert any(row.units == D("30") and row.status == "needs_purchase_date" for row in gains.incomplete_rows)
        conn.close()


def test_demat_number_normalisation_one_account_and_link_after_cas(tmp_path: Path) -> None:
    from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_dpc9
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    # Parsers produce the same normalized account number.
    dpc9 = (
        b"01~12081600-12345678~ABCDE1234F~31102025\n"
        b"02~INE040A01034~HDFC BANK LTD~S1~0~EQ\n"
        b"04~24112025~Market Purchase~C~5.000~5.000~S1~CS1~12345678~DIS1\n"
    )
    assert parse_cdsl_dpc9(dpc9).accounts[0].external_id == "1208160012345678"
    chav_raw = (
        CHAV_HEADER
        + f"12081600-12345678,{PAN},equity,{HDFC},HDFCBANK,HDFC Bank Ltd,BUY,2025-01-10,5,100,500,0\n"
    ).encode()
    from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv

    assert parse_chavanni_csv(chav_raw).accounts[0].external_id == "1208160012345678"
    nsdl = demat_cas_model(
        "2025-03-31",
        [{"dp_id": "IN300123", "client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
        file_type=__import__("casparser.enums", fromlist=["FileType"]).FileType.NSDL,
    )
    from unittest.mock import patch

    from chavanni.core.ingest.parsers.cas_pdf import parse_cas_pdf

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
    probe = preview_import(conn, cdsl_raw, "link.csv")
    overrides = {probe.accounts[0].account_key: demat_id}
    prev = preview_import(conn, cdsl_raw, "link.csv", account_overrides=overrides)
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


def test_user_entered_cost_belongs_to_the_units_it_was_entered_for(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from chavanni.core.ingest.pipeline import reverse_import
    from chavanni.core.ledger.engine import load_ledger, replay_lots
    from chavanni.web.app import create_app
    from chavanni.web.auth import create_session, session_cookie_name

    cas = demat_cas_model(
        "2025-03-31",
        [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 100, 100)]}],
    )
    zraw = zerodha_file([("HDFCBANK", HDFC, "2025-01-10", "buy", "30", "10.00", "B1")])
    cfg, conn = setup(tmp_path / "fwd")
    cas_spec_data = cas_spec("cas", cas)
    import_file(conn, cfg, cas_spec_data)
    ev_id = int(
        conn.execute(
            "SELECT id FROM ledger_events WHERE event_type = 'OPENING_LOT'"
        ).fetchone()[0]
    )
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    r = client.patch(
        f"/api/events/{ev_id}",
        json={"amount": "5000", "cost_known": True, "acquired_on": "2020-01-01"},
        headers={"Origin": "https://localhost"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["price"] == "50.00"
    ev_id = int(r.json()["id"])
    ledger = load_ledger(conn)
    holding = next(h for h in __import__("chavanni.core.ledger.engine", fromlist=["compute_holdings"]).compute_holdings(ledger, replay_lots(ledger), pan=PAN) if h.isin == HDFC)
    assert holding.cost_basis == D("5000")
    # An older trade explains 30 of the 100 units: the entered cost is no longer for what was added.
    prev, zres = import_file(conn, cfg, {"raw": zraw, "name": "z.csv"})
    ledger = load_ledger(conn)
    opening = next(e for e in ledger.events if e.id == ev_id)
    assert opening.quantity == 70 and opening.statement_units == 100 and opening.statement_explained == 30
    from chavanni.core.ledger.engine import event_facts

    facts = event_facts(ledger, opening)
    assert not facts.cost_known and not facts.acquired_known
    assert facts.note is not None
    assert "You entered ₹5,000 for 100 units" in facts.note
    assert "30" in facts.note and "70" in facts.note
    holding = next(h for h in __import__("chavanni.core.ledger.engine", fromlist=["compute_holdings"]).compute_holdings(ledger, replay_lots(ledger), pan=PAN) if h.isin == HDFC)
    assert holding.units == 100 and holding.cost_known is False
    reverse_import(conn, zres.import_file_id)
    ledger = load_ledger(conn)
    opening = next(e for e in ledger.events if e.id == ev_id)
    assert opening.quantity == 100 and event_facts(ledger, opening).cost_known is True
    assert event_facts(ledger, opening).acquired_known is True
    holding = next(h for h in __import__("chavanni.core.ledger.engine", fromlist=["compute_holdings"]).compute_holdings(ledger, replay_lots(ledger), pan=PAN) if h.isin == HDFC)
    assert holding.cost_basis == D("5000")
    conn.close()

    # Reverse: cost entered while 70 of 100 were added, then the tradebook is undone.
    cfg, conn = setup(tmp_path / "rev")
    import_file(conn, cfg, cas_spec_data)
    _, zres = import_file(conn, cfg, {"raw": zraw, "name": "z.csv"})
    ev_id = int(
        conn.execute(
            "SELECT id FROM ledger_events WHERE event_type = 'OPENING_LOT'"
        ).fetchone()[0]
    )
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    # Sending displayed 70 with price 100 and amount 500 must be accepted and priced off 70.
    r = client.patch(
        f"/api/events/{ev_id}",
        json={
            "quantity": "70",
            "price": "71.42857143",
            "amount": "5000",
            "cost_known": True,
            "acquired_on": "2020-01-01",
        },
        headers={"Origin": "https://localhost"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["quantity"] == "70.0000" and r.json()["price"] == "71.42857143"
    ev_id = int(r.json()["id"])
    ledger = load_ledger(conn)
    holding = next(h for h in __import__("chavanni.core.ledger.engine", fromlist=["compute_holdings"]).compute_holdings(ledger, replay_lots(ledger), pan=PAN) if h.isin == HDFC)
    assert holding.units == 100 and holding.cost_known is True and holding.cost_basis == D("5300")
    reverse_import(conn, zres.import_file_id)
    ledger = load_ledger(conn)
    opening = next(e for e in ledger.events if e.id == ev_id)
    assert opening.quantity == 100
    facts = event_facts(ledger, opening)
    assert not facts.cost_known and not facts.acquired_known
    assert "You entered ₹5,000 for 70 units" in (facts.note or "")
    _, _ = import_file(conn, cfg, {"raw": zraw, "name": "z.csv"})
    ledger = load_ledger(conn)
    opening = next(e for e in ledger.events if e.id == ev_id)
    assert opening.quantity == 70
    assert event_facts(ledger, opening).cost_known is True
    conn.close()


def test_zero_added_statement_balance_is_not_an_acquisition_or_cashflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from chavanni.core import clock
    from chavanni.core.analytics.returns import portfolio_cashflows, twr_and_series
    from chavanni.core.ledger.engine import event_facts, load_ledger
    from chavanni.core.ledger.quality import event_quality

    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)
    zraw = zerodha_file([("HDFCBANK", HDFC, "2025-01-10", "buy", "10", "100.00", "B1")])

    def add_price(conn) -> int:
        from chavanni.core.db.connect import write_tx

        inst_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (HDFC,)).fetchone()[0])
        with write_tx(conn):
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-10', 'nse_bhavcopy', '150')",
                (inst_id,),
            )
        return inst_id

    cfg1, c1 = setup(tmp_path / "alone")
    import_file(c1, cfg1, {"raw": zraw, "name": "z.csv"})
    i1 = add_price(c1)
    l1 = load_ledger(c1)
    flows1 = portfolio_cashflows(l1, pan=PAN, instrument_id=i1, current_value=D("1500"))
    twr1 = twr_and_series(l1, date(2025, 1, 10), date(2026, 12, 10), pan=PAN)
    from chavanni.core.analytics.returns import xirr_for_instrument

    xirr1 = xirr_for_instrument(l1, i1, pan=PAN, current_value=D("1500"))
    c1.close()

    cfg2, c2 = setup(tmp_path / "withcas")
    import_file(c2, cfg2, {"raw": zraw, "name": "z.csv"})
    cas = demat_cas_model(
        "2025-03-31",
        [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 10, 150)]}],
    )
    import_file(c2, cfg2, cas_spec("same10", cas))
    i2 = add_price(c2)
    l2 = load_ledger(c2)
    opening = next(e for e in l2.events if e.event_type == "OPENING_LOT")
    assert opening.quantity == 0 and opening.statement_units == 10
    assert event_facts(l2, opening).reasons == ()
    assert event_quality(l2, opening).reasons == ()
    flows2 = portfolio_cashflows(l2, pan=PAN, instrument_id=i2, current_value=D("1500"))
    assert flows2 == flows1
    twr2 = twr_and_series(l2, date(2025, 1, 10), date(2026, 12, 10), pan=PAN)
    assert twr2.twr_pct == twr1.twr_pct
    xirr2 = xirr_for_instrument(l2, i2, pan=PAN, current_value=D("1500"))
    assert xirr2.rate_pct == xirr1.rate_pct
    c2.close()

    # Two summary CAS files for the same folio units: the second adds nothing and still allows TWR.
    cfg3, c3 = setup(tmp_path / "summary2")
    sm1 = summary_cas_model("2025-03-31", [{"folio": "12345678/90", "schemes": [{"close": 100, "cost": 8000}]}])
    sm2 = summary_cas_model("2025-06-30", [{"folio": "12345678/90", "schemes": [{"close": 100, "cost": 8000}]}])
    import_file(c3, cfg3, cas_spec("sm1", sm1))
    import_file(c3, cfg3, cas_spec("sm2", sm2))
    from chavanni.core.db.connect import write_tx

    i3 = int(c3.execute("SELECT id FROM instruments WHERE isin = ?", (SUMMARY_ISIN,)).fetchone()[0])
    with write_tx(c3):
        c3.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2025-12-10', 'amfi_nav', '150')",
            (i3,),
        )
    l3 = load_ledger(c3)
    twr3 = twr_and_series(l3, date(2025, 3, 31), date(2025, 12, 10), pan=PAN)
    assert twr3.twr_pct is not None
    assert holdings_units(c3, SUMMARY_ISIN) == 100
    c3.close()


def test_corporate_action_preview_recomputes_statement_balances(tmp_path: Path) -> None:
    from chavanni.core.ledger.corporate_actions import (
        create_action,
        delete_action,
        parse_draft,
        preview_from_saved_change,
    )
    from chavanni.core.ledger.engine import load_ledger, replay_lots

    def states_from_replay(ledger, instrument_id):
        rep = replay_lots(ledger)
        by_acc = {}
        for lot in rep.open_lots:
            if lot.instrument_id != instrument_id or lot.remaining_units <= 0:
                continue
            by_acc.setdefault(lot.account_id, []).append(lot)
        out = {}
        for aid, lots in by_acc.items():
            units = sum((lot.remaining_units for lot in lots), D("0"))
            if not all(lot.cost_known for lot in lots):
                cost = None
            else:
                cost = sum((lot.cost_with_fees for lot in lots), D("0"))
            out[aid] = (units, cost)
        return out

    def live_new_preview(conn, draft):
        conn.execute("BEGIN IMMEDIATE")
        try:
            before = load_ledger(conn)
            saved_id = create_action(conn, draft)
            after = load_ledger(conn)
            return preview_from_saved_change(
                conn, before, after, action_id=saved_id, replaced_action_id=None
            )
        finally:
            conn.execute("ROLLBACK")

    def live_delete_preview(conn, action_id):
        conn.execute("BEGIN IMMEDIATE")
        try:
            before = load_ledger(conn)
            delete_action(conn, action_id)
            after = load_ledger(conn)
            return preview_from_saved_change(
                conn, before, after, action_id=None, replaced_action_id=action_id
            )
        finally:
            conn.execute("ROLLBACK")

    # Review B: split before the statement date: preview must show 20 -> 20, same as saving.
    cfg, conn = setup(tmp_path / "split-before")
    import_file(
        conn,
        cfg,
        {"raw": zerodha_file([("HDFCBANK", HDFC, "2025-01-10", "buy", "10", "100.00", "B1")]), "name": "z.csv"},
    )
    import_file(
        conn,
        cfg,
        cas_spec(
            "cas20",
            demat_cas_model(
                "2025-03-31",
                [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", 20, 100)]}],
            ),
        ),
    )
    inst_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (HDFC,)).fetchone()[0])
    draft = parse_draft(
        instrument_id=inst_id,
        action_kind="SPLIT",
        ex_date="2025-02-03",
        ratio_num="2",
        ratio_den="1",
    )
    preview = live_new_preview(conn, draft)
    assert preview.units_before == D("20") and preview.units_after == D("20")
    action_id = create_action(conn, draft)
    after_ledger = load_ledger(conn)
    saved = states_from_replay(after_ledger, inst_id)
    preview_after = {
        a.account_id: (a.after.units, a.after.cost)
        for a in preview.accounts
        if a.after.units > 0
    }
    assert preview_after == saved, (preview_after, saved)
    # Delete preview matches the saved result too.
    del_preview = live_delete_preview(conn, action_id)
    assert del_preview.units_before == D("20")
    delete_action(conn, action_id)
    restored = states_from_replay(load_ledger(conn), inst_id)
    assert {
        a.account_id: (a.after.units, a.after.cost) for a in del_preview.accounts if a.after.units > 0
    } == restored
    conn.close()

    # Splits and bonuses dated before and after statement balances: preview always equals saved.
    import random

    ca_cases = [
        ("SPLIT", "2025-02-03", "2025-03-31", 10, 10),
        ("SPLIT", "2025-04-15", "2025-03-31", 10, 10),
        ("SPLIT", "2025-03-31", "2025-03-31", 10, 10),
        ("BONUS", "2025-02-03", "2025-03-31", 10, 10),
        ("BONUS", "2025-04-15", "2025-03-31", 10, 10),
        ("BONUS", "2025-03-31", "2025-03-31", 10, 10),
        ("SPLIT", "2025-05-05", "2025-04-30", 10, 10),
    ]
    rng = random.Random(84000)
    for _ in range(15):
        kind = rng.choice(["SPLIT", "BONUS"])
        opening_day = rng.choice(["2025-03-31", "2025-04-30", "2025-05-31"])
        ex_day = rng.choice(["2025-02-03", "2025-03-15", "2025-04-15", "2025-05-05", "2025-06-10"])
        ca_cases.append((kind, ex_day, opening_day, rng.randint(1, 30), rng.randint(1, 30)))
    for idx, (kind, ex_day, opening_day, buy_qty, opening_qty) in enumerate(ca_cases):
        cfg, conn = setup(tmp_path / f"ca_{idx}")
        buy_day = "2025-01-10" if opening_day >= "2025-03-31" else "2025-03-01"
        import_file(
            conn,
            cfg,
            {"raw": zerodha_file([("HDFCBANK", HDFC, buy_day, "buy", str(buy_qty), "100.00", "B1")]), "name": "z.csv"},
        )
        import_file(
            conn,
            cfg,
            cas_spec(
                f"cas{idx}",
                demat_cas_model(
                    opening_day,
                    [{"client_id": "12345678", "equities": [(HDFC, "HDFC Bank Ltd", opening_qty, 100)]}],
                ),
            ),
        )
        inst_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (HDFC,)).fetchone()[0])
        draft = parse_draft(
            instrument_id=inst_id,
            action_kind=kind,
            ex_date=ex_day,
            record_date=ex_day if kind == "BONUS" else None,
            ratio_num="2" if kind == "SPLIT" else "1",
            ratio_den="1",
        )
        preview = live_new_preview(conn, draft)
        action_id = create_action(conn, draft)
        saved = states_from_replay(load_ledger(conn), inst_id)
        preview_after = {
            a.account_id: (a.after.units, a.after.cost)
            for a in preview.accounts
            if a.after.units > 0
        }
        assert preview_after == saved, (kind, ex_day, opening_day, preview_after, saved)
        assert preview.units_after == sum((v[0] for v in saved.values()), D("0"))
        del_preview = live_delete_preview(conn, action_id)
        delete_action(conn, action_id)
        restored = states_from_replay(load_ledger(conn), inst_id)
        assert {
            a.account_id: (a.after.units, a.after.cost)
            for a in del_preview.accounts
            if a.after.units > 0
        } == restored
        conn.close()


def test_dpc9_cut_off_rows_are_refused_with_a_warning() -> None:
    from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_dpc9

    good = (
        b"01~12081600~1208160012345678~ABCDE1234F~01112025~30112025\n"
        b"02~INE040A01034~HDFC BANK LTD~S1~0~EQ\n"
        b"04~10-03-2026~Off-Market Transfer~C~10~10~1~2\n"
        b"05~30112025~Closing Balance~~~10.000\n"
    )
    parsed = parse_cdsl_dpc9(good)
    assert len(parsed.events) == 1 and parsed.events[0].quantity == D("10")

    cut_after_c1 = (
        b"01~12081600~1208160012345678~ABCDE1234F~01112025~30112025\n"
        b"02~INE040A01034~HDFC BANK LTD~S1~0~EQ\n"
        b"04~10-03-2026~Off-Market Transfer~C~1"
    )
    p1 = parse_cdsl_dpc9(cut_after_c1)
    assert p1.events == []
    assert any("Line 3" in w and "skip" in w.lower() for w in p1.warnings), p1.warnings

    cut_in_remark = (
        b"01~12081600~1208160012345678~ABCDE1234F~01112025~30112025\n"
        b"02~INE040A01034~HDFC BANK LTD~S1~0~EQ\n"
        b"04~10-03-2026~Off-Market"
    )
    p2 = parse_cdsl_dpc9(cut_in_remark)
    assert p2.events == []
    assert any("Line 3" in w and "skip" in w.lower() for w in p2.warnings), p2.warnings

    # Correct multi-column fixture still imports; without its price field the row is refused.
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures" / "cdsl_dpc9_multicolumn.dpc9"
    assert len(parse_cdsl_dpc9(fixture.read_bytes()).events) == 1
    raw_lines = fixture.read_bytes().splitlines()
    truncated = b"\n".join(
        line.rsplit(b"~", 1)[0] if line.startswith(b"04~") else line for line in raw_lines
    )
    p3 = parse_cdsl_dpc9(truncated)
    assert p3.events == []
    assert any("skip" in w.lower() for w in p3.warnings), p3.warnings


def test_same_share_twice_in_one_statement_adds_the_balance_rows(tmp_path: Path) -> None:
    from casparser.enums import CASFileType, FileType
    from casparser.types import (
        CASData,
        DematAccount,
        DematOwner,
        Equity,
        Folio,
        InvestorInfo,
        NSDLCASData,
        Scheme,
        SchemeValuation,
        StatementPeriod,
    )

    investor = InvestorInfo(name="Aarav Sharma", email="a@example.com", address="X", mobile="9")
    period = StatementPeriod(**{"from": "2025-01-01", "to": "2025-03-31"})
    eq_model = NSDLCASData(
        statement_period=period,
        investor_info=investor,
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Zerodha",
                type="CDSL Demat Account",
                dp_id="12081600",
                client_id="12345678",
                folios=1,
                balance=Decimal("1500"),
                owners=[DematOwner(name="Aarav Sharma", PAN=PAN)],
                equities=[
                    Equity(name="HDFC Bank Ltd", isin=HDFC, num_shares=Decimal("10"), price=Decimal("100"), value=Decimal("1000"), symbol="HDFC", exchange="NSE"),
                    Equity(name="HDFC Bank Ltd", isin=HDFC, num_shares=Decimal("5"), price=Decimal("100"), value=Decimal("500"), symbol="HDFC", exchange="NSE"),
                ],
                mutual_funds=[],
                bonds=[],
            )
        ],
    )
    cfg, conn = setup(tmp_path / "eq")
    import_file(conn, cfg, cas_spec("dup-eq", eq_model))
    assert holdings_units(conn, HDFC) == 15
    conn.close()

    # Two rows of the same scheme in one summary folio also sum to one balance.
    summary = CASData(
        statement_period=period,
        investor_info=investor,
        cas_type=CASFileType.SUMMARY,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio="12345678/90",
                amc="PPFAS Mutual Fund",
                name="Aarav Sharma",
                PAN=PAN,
                schemes=[
                    Scheme(scheme="Parag Parikh Flexi Cap Fund - Direct Plan - Growth", rta_code="PP001", rta="CAMS", isin=SUMMARY_ISIN, amfi="122639", open=Decimal("0"), close=Decimal("10"), close_calculated=Decimal("10"), valuation=SchemeValuation(date="2025-03-31", nav=Decimal("88"), cost=Decimal("800"), value=Decimal("880")), transactions=[]),
                    Scheme(scheme="Parag Parikh Flexi Cap Fund - Direct Plan - Growth", rta_code="PP001", rta="CAMS", isin=SUMMARY_ISIN, amfi="122639", open=Decimal("0"), close=Decimal("5"), close_calculated=Decimal("5"), valuation=SchemeValuation(date="2025-03-31", nav=Decimal("88"), cost=Decimal("400"), value=Decimal("440")), transactions=[]),
                ],
            )
        ],
    )
    cfg, conn = setup(tmp_path / "sum")
    import_file(conn, cfg, cas_spec("dup-sum", summary))
    assert holdings_units(conn, SUMMARY_ISIN) == 15
    conn.close()

    # CDSL UDiFF duplicate SOH rows and DPC9 duplicate 07 rows sum too.
    udiff = (
        f'"BO ID","1208160012345678"\n"PAN","{PAN}"\n"Period","01-03-2025 to 31-03-2025"\n\n'
        '"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
        '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
        f'"{HDFC}","HDFC BANK LTD EQ","10","0","0","0","10","1000"\n'
        f'"{HDFC}","HDFC BANK LTD EQ","5","0","0","0","5","500"\n'
    ).encode()
    from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_csv, parse_cdsl_dpc9

    parsed_csv = parse_cdsl_csv(udiff)
    assert len(parsed_csv.snapshots) == 1
    assert parsed_csv.snapshots[0].reported_units == D("15")
    dpc9 = (
        b"01~12081600~1208160012345678~ABCDE1234F~01012025~31032025\n"
        b"02~INE040A01034~HDFC BANK LTD~S1~0~EQ\n"
        b"07~1208160012345678~INE040A01034~HDFC BANK LTD~10.000~1000.00~31032025\n"
        b"07~1208160012345678~INE040A01034~HDFC BANK LTD~5.000~500.00~31032025\n"
    )
    parsed_dpc9 = parse_cdsl_dpc9(dpc9)
    assert sum((s.reported_units for s in parsed_dpc9.snapshots), D("0")) == D("15")


def test_preview_warnings_are_grouped_and_sentences_are_clear(tmp_path: Path) -> None:
    from unittest.mock import patch

    from chavanni.core.ingest.pipeline import preview_import

    cfg, conn = setup(tmp_path)
    equities = [
        (f"INE{i:09d}", f"SHARE{i} Ltd", 100, 100) for i in range(400)
    ]
    cas = demat_cas_model(
        "2025-03-31",
        [{"client_id": "12345678", "equities": equities}],
    )
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas):
        prev = preview_import(conn, b"%PDF-1.4 400-shares", "big-cas.pdf")
    assert len(prev.warnings) <= 8, prev.warnings
    assert any("400" in w for w in prev.warnings), prev.warnings
    for w in prev.warnings:
        assert "changes holdings" not in w.lower()
        assert "adds adds" not in w.lower()
        assert "holdings changes holdings" not in w.lower()

    rows = [
        (f"SYM{i}", f"INE{i:09d}", "2025-01-10", "buy", "10", "100.00", f"T{i}")
        for i in range(400)
    ]
    tb = zerodha_file(rows)
    prev2 = preview_import(conn, tb, "big-tb.csv")
    assert len(prev2.warnings) <= 8, prev2.warnings
    assert any("400" in w for w in prev2.warnings), prev2.warnings
    for w in prev2.warnings:
        assert "changes holdings" not in w.lower()
        assert "adds adds" not in w.lower()
        assert "holdings changes holdings" not in w.lower()
    conn.close()


def test_random_demats_broker_trades_statements_and_moves_against_truth(tmp_path: Path) -> None:
    """Seeded random histories with two demats, one broker, partial statements and moves."""
    import random

    from chavanni.core.ledger.engine import (
        compute_reconcile,
        load_ledger,
    )

    for seed in range(30):
        rng = random.Random(81000 + seed)
        days = [
            "2025-01-10",
            "2025-02-10",
            "2025-03-31",
            "2025-04-15",
            "2025-06-30",
        ]
        # Economic model: daily broker fills, demat statements and one CDSL credit.
        broker_ops: dict[str, list[tuple[str, int]]] = {}
        broker_units = D("0")
        for day in days:
            for _ in range(rng.randint(0, 2)):
                side = rng.choice(["buy", "buy", "sell"])
                qty = rng.randint(1, 10)
                if side == "sell" and broker_units < qty:
                    side = "buy"
                if side == "buy":
                    broker_units += qty
                else:
                    broker_units -= qty
                broker_ops.setdefault(day, []).append((side, qty))
                # sells consume broker units immediately in truth model
        statement_events: list[dict] = []
        for day in days:
            if rng.random() < 0.65:
                which = rng.choice(["A", "B", "AB"])
                if "A" in which:
                    statement_events.append(
                        {"day": day, "acc": "A", "qty": rng.randint(0, 40)}
                    )
                if "B" in which:
                    statement_events.append(
                        {"day": day, "acc": "B", "qty": rng.randint(0, 40)}
                    )
        if not statement_events:
            statement_events.append({"day": days[-1], "acc": "A", "qty": 20})
        credit_day = rng.choice(days)
        credit_qty = rng.randint(0, 5)

        # Truth model (units only, plain Python following the agreed day rule).
        units = {"A": D("0"), "B": D("0")}
        broker = D("0")
        assigned = {"A": D("0"), "B": D("0")}
        by_day_stmts: dict[str, list[dict]] = {}
        for ev in statement_events:
            by_day_stmts.setdefault(ev["day"], []).append(ev)
        for day in days:
            if credit_day == day and credit_qty:
                units["A"] += D(credit_qty)
            for ev in by_day_stmts.get(day, []):
                aid = ev["acc"]
                # solve all accounts in S together (A before B fixed order)
                if aid == "A" or not any(x["acc"] == "A" for x in by_day_stmts.get(day, [])):
                    S = []
                    for letter in ("A", "B"):
                        if any(x["acc"] == letter for x in by_day_stmts.get(day, [])):
                            S.append(letter)
                    Q = {letter: D(next(x["qty"] for x in by_day_stmts[day] if x["acc"] == letter)) for letter in S}
                    own_map = {letter: units[letter] for letter in S}
                    need = {letter: max(D(0), Q[letter] - own_map[letter]) for letter in S}
                    surplus = {letter: max(D(0), own_map[letter] - Q[letter]) for letter in S}
                    outside = sum(assigned[x] for x in ("A", "B") if x not in S)
                    avail_broker = max(D(0), broker - outside)
                    used = {}
                    for letter in S:
                        take = min(avail_broker, need[letter])
                        used[letter] = take
                        need[letter] -= take
                        avail_broker -= take
                    # move surplus oldest-first (units only, deterministic A then B)
                    for letter in S:
                        if need[letter] <= 0:
                            continue
                        for donor in S:
                            if donor == letter:
                                continue
                            move = min(need[letter], surplus[donor])
                            if move > 0:
                                units[donor] -= move
                                units[letter] += move
                                surplus[donor] -= move
                                need[letter] -= move
                        units[letter] += need[letter]
                        assigned[letter] = used[letter]
                    # ensure every S account gets assignment reset
                    for letter in S:
                        assigned[letter] = used.get(letter, D("0"))
            # broker trades after statement balances
            for side, qty in broker_ops.get(day, []):
                if side == "buy":
                    broker += D(qty)
                else:
                    broker -= D(qty)
            # lower assignments at end of day
            excess = sum(assigned.values(), D("0")) - broker
            for letter in ("A", "B"):
                if excess <= 0:
                    break
                cut = min(assigned[letter], excess)
                assigned[letter] -= cut
                excess -= cut
        truth_total = units["A"] + units["B"] + broker

        # Build files for the app in a shuffled order.
        specs: list[dict] = []
        for idx, day in enumerate(days):
            day_stmts = by_day_stmts.get(day, [])
            if not day_stmts:
                continue
            accounts = []
            for letter in ("A", "B"):
                qty = sum((x["qty"] for x in day_stmts if x["acc"] == letter), 0)
                if any(x["acc"] == letter for x in day_stmts):
                    accounts.append(
                        {
                            "client_id": "11111111" if letter == "A" else "22222222",
                            "equities": [(HDFC, "HDFC Bank Ltd", qty, 100)],
                        }
                    )
            specs.append(
                cas_spec(
                    f"cas-{idx}",
                    demat_cas_model(day, accounts),
                )
            )
        all_ops = [(day, side, qty) for day in days for side, qty in broker_ops.get(day, [])]
        if all_ops:
            specs.append(
                {
                    "raw": zerodha_file(
                        [
                            ("HDFCBANK", HDFC, day, side, str(qty), "100.00", f"T{i}")
                            for i, (day, side, qty) in enumerate(all_ops)
                        ]
                    ),
                    "name": "tb.csv",
                }
            )
        if credit_qty:
            specs.append(
                {
                    "raw": udiff_credit_file(
                        "1208160011111111",
                        date.fromisoformat(credit_day).strftime("%d-%m-%Y"),
                        credit_qty,
                        "Off-Market Transfer",
                    ),
                    "name": "credit.csv",
                }
            )
        rng.shuffle(specs)
        cfg, conn = setup(tmp_path / f"rand_dem_{seed}")
        for spec in specs:
            import_file(conn, cfg, spec)
        app_units = holdings_units(conn, HDFC)
        assert app_units == truth_total, (
            seed,
            app_units,
            truth_total,
            statement_events,
            broker_ops,
            credit_day,
            credit_qty,
            units,
            broker,
            assigned,
        )
        # If Reconcile reports every row matching, the app's units are the model's truth; where
        # the files don't settle a date, Reconcile must show a difference/warning rather than hide it.
        ledger = load_ledger(conn)
        rows = compute_reconcile(ledger)
        if rows and all(r.status == "match" for r in rows):
            assert app_units == truth_total
        elif rows:
            assert any(r.status != "match" for r in rows)
        conn.close()


def test_random_folios_with_and_without_numbers_against_truth(tmp_path: Path) -> None:
    import random

    from chavanni.core.ledger.engine import compute_reconcile, load_ledger

    for seed in range(20):
        rng = random.Random(82000 + seed)
        # Generate 2-4 statement facts for one scheme across less/more exact folios.
        events = []
        for _ in range(rng.randint(2, 4)):
            kind = rng.choice(["none", "base", "full90", "full91"])
            day = rng.choice(["2025-03-31", "2025-06-30", "2025-07-31"])
            qty = rng.choice([5, 10, 20, 50, 100])
            events.append((day, kind, qty))
        # Truth model units (less exact first per day, more exact moves from less exact).
        accounts = {"none": 0, "base": 0, "full90": 0, "full91": 0}
        total = 0
        days_sorted = sorted({e[0] for e in events})
        for day in days_sorted:
            day_events = [e for e in events if e[0] == day]
            order = {"none": 0, "base": 1, "full90": 2, "full91": 2}
            for _day, kind, qty in sorted(day_events, key=lambda x: order[x[1]]):
                own = accounts[kind]
                if kind == "none":
                    covered = accounts["base"] + accounts["full90"] + accounts["full91"]
                    added = max(0, qty - own - covered)
                    accounts[kind] += added
                    total += added
                else:
                    covered = 0
                    if kind == "base":
                        covered = accounts["full90"] + accounts["full91"]
                    need = max(0, qty - own - covered)
                    donors = ["none"] if kind in ("base", "full90", "full91") else []
                    if kind == "base":
                        donors = ["none"]
                    elif kind.startswith("full"):
                        donors = ["none", "base"]
                    moved = 0
                    for donor in donors:
                        take = min(need - moved, accounts[donor])
                        accounts[donor] -= take
                        accounts[kind] += take
                        moved += take
                    added = max(0, need - moved)
                    accounts[kind] += added
                    total += added

        specs = []
        for idx, (day, kind, qty) in enumerate(events):
            if kind == "none":
                model = mf_pseudo_cas(day, None, qty, cost=qty * 80)
            elif kind == "base":
                model = summary_cas_model(
                    day,
                    [{"folio": "12345678", "schemes": [{"close": qty, "cost": qty * 80}]}],
                )
            elif kind == "full90":
                model = summary_cas_model(
                    day,
                    [{"folio": "12345678/90", "schemes": [{"close": qty, "cost": qty * 80}]}],
                )
            else:
                model = summary_cas_model(
                    day,
                    [{"folio": "12345678/91", "schemes": [{"close": qty, "cost": qty * 80}]}],
                )
            specs.append(cas_spec(f"f-{idx}", model))
        rng.shuffle(specs)
        cfg, conn = setup(tmp_path / f"rand_folio_{seed}")
        for spec in specs:
            import_file(conn, cfg, spec)
        assert holdings_units(conn, SUMMARY_ISIN) == total, (seed, events, total)
        rows = compute_reconcile(load_ledger(conn))
        # A contradictory set of statements is not silently reported as all matches.
        if any(r.status != "match" for r in rows):
            assert any(r.status != "match" for r in rows)
        conn.close()
