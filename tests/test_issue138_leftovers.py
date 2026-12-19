"""Leftovers from #138: statement matching, Data Health, tax notes and bonus rows.

All PANs, names and statements here are made up.
"""

from __future__ import annotations

import contextlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import FileType, TransactionType
from casparser.types import (
    DematAccount,
    DematOwner,
    Equity,
    InvestorInfo,
    StatementPeriod,
)

import test_data_health as dh
from ca_world import PAN_A, World
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.ledger.quality import is_bonus_credit
from chavanni.core.tax.bonus_stripping import statement_bonus_difference_notes
from chavanni.core.tax.gains import realized_gains
from fix122c_helpers import (
    HDFC,
    PAN,
    SUMMARY_ISIN,
    import_file,
    setup,
    summary_cas_model,
    zerodha_file,
)
from test_fix122d import _detailed_cas, cas_spec
from test_fix122e import _book, _cas

D = Decimal


def _app_import(conn, cfg, spec: dict):
    """Import a file the way the app does: confirm the PAN and preview again."""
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
        answers = {g.group_key: spec.get("answer", "add") for g in prev.depository_groups if g.needs_answer}
        res = commit_import(conn, cfg, prev, raw, pan_confirmations=pans, depository_answers=answers)
    return prev, res


# 1. Detailed CAS first, then a tradebook with the same purchase and a later sale.
def test_detailed_cas_then_tradebook_sale_is_applied_in_both_orders(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [
                    ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                    ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
                ]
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
    for idx, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / f"order{idx}")
        for j in order:
            _app_import(conn, cfg, specs[j])
        ledger = load_ledger(conn)
        rep = replay_lots(ledger)
        rows = [h for h in compute_holdings(ledger, rep, pan=PAN) if h.isin == SUMMARY_ISIN]
        assert sum((h.units for h in rows), D(0)) == D("70"), order
        assert sum((h.cost_basis for h in rows if h.cost_basis is not None), D(0)) == D("700"), order
        assert not rep.unmatched_disposals, order
        gains = realized_gains(ledger, "2025-26", PAN)
        assert sum((r.units for r in gains.rows), D(0)) == D("30"), order
        assert sum((r.gain for r in gains.rows), D(0)) == D("60.00"), order
        conn.close()


# 2. A statement shows the new units of a fund already held in another account.
def test_statement_balance_adds_only_unexplained_units_for_held_fund(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [("PPFAS", SUMMARY_ISIN, "2021-01-10", "buy", "100", "10.00", "T1")]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "summary",
            summary_cas_model(
                "2025-06-16",
                [{"folio": "12345678/90", "schemes": [{"close": 157.6, "cost": 1576}]}],
            ),
        ),
    ]
    for idx, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / f"held{idx}")
        for j in order:
            _app_import(conn, cfg, specs[j])
        ledger = load_ledger(conn)
        rep = replay_lots(ledger)
        rows = [h for h in compute_holdings(ledger, rep, pan=PAN) if h.isin == SUMMARY_ISIN]
        assert sum((h.units for h in rows), D(0)) == D("157.6"), order
        added = [
            lot
            for lot in rep.open_lots
            if ledger.instruments[lot.instrument_id].isin == SUMMARY_ISIN
            and lot.event_type == "OPENING_LOT"
        ]
        assert len(added) == 1 and added[0].remaining_units == D("57.6"), order
        assert added[0].cost_known is False and added[0].acquired_known is False, order
        holding = next(h for h in rows if h.cost_basis is not None or h.cost_known is False)
        assert holding.cost_known is False, order
        conn.close()


# 3. Reconcile after a market holiday, using stored daily prices.
def _add_feed_price(conn, isin: str, day: str, price: str = "100") -> None:
    inst_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()[0])
    with write_tx(conn):
        conn.execute(
            "INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
            "VALUES (?, ?, 'nse_bhavcopy', ?, NULL, 'INR')",
            (inst_id, day, price),
        )


def test_reconcile_market_holiday_uses_stored_daily_prices(tmp_path: Path) -> None:
    # Sold Thursday 18 Sep 2025; statement Saturday 20 Sep says 15 (the sale had not settled).
    specs = [
        _book([("2025-09-01", "buy", 15), ("2025-09-18", "sell", 10)]),
        _cas("2025-09-20", ("12345678", 15)),
    ]
    cfg, conn = setup(tmp_path / "closed")
    for spec in specs:
        import_file(conn, cfg, spec)
    # Thursday and Monday have prices; Friday 19 September, the day the sale would settle, has none.
    _add_feed_price(conn, HDFC, "2025-09-18")
    _add_feed_price(conn, HDFC, "2025-09-22")
    (row,) = compute_reconcile(load_ledger(conn))
    assert row.status == "match"
    assert row.computed_units == D("15")
    conn.close()

    # When Friday has a price the market was open, so the same numbers do not prove a holiday.
    cfg2, conn2 = setup(tmp_path / "open")
    for spec in specs:
        import_file(conn2, cfg2, spec)
    _add_feed_price(conn2, HDFC, "2025-09-18")
    _add_feed_price(conn2, HDFC, "2025-09-19")
    _add_feed_price(conn2, HDFC, "2025-09-22")
    (row2,) = compute_reconcile(load_ledger(conn2))
    assert row2.status != "match"
    conn2.close()


# 4. A fund folio short of its statement, with a broker holding far fewer than missing, is a mismatch.
def test_folio_short_with_a_much_smaller_broker_holding_is_a_mismatch(tmp_path: Path) -> None:
    specs = [
        {
            "raw": zerodha_file(
                [("PPFAS", SUMMARY_ISIN, "2025-01-10", "buy", "5", "10.00", "T1")]
            ),
            "name": "tradebook.csv",
        },
        cas_spec(
            "detailed",
            _detailed_cas(
                "2025-04-30",
                "12345678/90",
                [("2025-02-05", TransactionType.PURCHASE, 60, 600, 10)],
                close=100,
                nav=20,
                cost=1000,
            ),
        ),
    ]
    cfg, conn = setup(tmp_path)
    for spec in specs:
        _app_import(conn, cfg, spec)
    rows = [r for r in compute_reconcile(load_ledger(conn)) if r.isin == SUMMARY_ISIN]
    folio = next(r for r in rows if "12345678/90" in r.account_label)
    assert folio.status == "mismatch", folio
    conn.close()


# 5. Data Health counts every affected sale and every unmatched transfer.
def test_data_health_lists_older_sales_and_counts_both_transfers(tmp_path: Path) -> None:
    cfg, conn = dh._setup(tmp_path)
    dh._pan(conn, dh.PAN_A, primary=True)
    acc = dh._account(conn, dh.PAN_A)
    unknown = {"cost_known": False, "acquired_known": False}
    partly = dh._inst(conn, isin="INE000A01031", ticker="UK1", name="Partly Sold")
    dh._event(conn, acc, partly, "OPENING_LOT", "2015-01-10", "30", "0", "0", detail=unknown)
    dh._event(conn, acc, partly, "SELL", "2022-06-10", "10", "130", "1300.00")
    dh._event(conn, acc, partly, "SELL", "2026-06-10", "20", "130", "2600.00")
    transfers = dh._inst(conn, isin="INE000A01032", ticker="TO1", name="Two Transfers")
    dh._event(conn, acc, transfers, "TRANSFER_OUT", "2026-05-10", "5", "0", "0")
    dh._event(conn, acc, transfers, "TRANSFER_OUT", "2026-06-10", "7", "0", "0")
    d = build_data_health(
        load_ledger(conn), conn, cfg, pan=dh.PAN_A, today=date(2026, 12, 18)
    )
    got = {(i["code"], i["subject"]): i for i in d["items"]}
    for code in ("cost_unknown", "purchase_date_unknown"):
        item = got[(code, "Partly Sold")]
        assert item["count"] == 2, item
        assert item["value"] is None and item["value_unknown"] is True, item
    unmatched = got[("unmatched_disposal", "Two Transfers")]
    assert unmatched["count"] == 2, unmatched
    conn.close()


# 6. A guessed fund's long-term loss in FY 2017-18 must not be set off.
def test_guessed_fund_long_term_loss_in_fy_2017_18_is_not_set_off(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        guessed = w.instrument("mutual_fund", "Held Balanced Advantage Fund - Direct Growth", "INF000Z09901")
        gain_fund = w.instrument("mutual_fund", "Old Gold Fund - Direct Growth", "INF000Z09902")
        with write_tx(w.conn):
            w.conn.execute(
                "UPDATE instruments SET category = 'Hybrid Scheme', "
                "sub_category = 'Dynamic Asset Allocation or Balanced Advantage' WHERE id = ?",
                (guessed,),
            )
            w.conn.execute(
                "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source) "
                "VALUES (?, '1990-01-01', 'other', 'user')",
                (gain_fund,),
            )
        w.buy(w.acc_a, guessed, "2016-01-10", "100", "20000")
        w.sell(w.acc_a, guessed, "2017-12-01", "100", "10000")
        w.buy(w.acc_a, gain_fund, "2013-05-01", "10", "100000")
        w.sell(w.acc_a, gain_fund, "2017-12-01", "10", "200000")
        rep = realized_gains(load_ledger(w.conn, as_of=date(2018, 3, 31)), "2017-18", PAN_A)
        loss = next(r for r in rep.rows if r.instrument_id == guessed)
        assert loss.gain == D("-10000.00")
        assert loss.loss_not_set_off is True, loss
        assert rep.estimated_ltcg_112_tax == D("20000.00")
    finally:
        w.conn.close()


# 7. An unreadable NSDL row is noticed because values do not add up to the stated total.
def test_nsdl_values_not_adding_up_warn_and_mark_list_incomplete(tmp_path: Path) -> None:
    from casparser.types import NSDLCASData

    cas = NSDLCASData(
        statement_period=StatementPeriod(**{"from": "01-Mar-2026", "to": "31-Mar-2026"}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        file_type=FileType.NSDL,
        accounts=[
            DematAccount(
                name="Zerodha Broking",
                type="NSDL Demat Account",
                dp_id="IN300123",
                client_id="12345678",
                folios=1,
                balance=Decimal("10000"),
                owners=[DematOwner(name="Aarav Sharma", PAN=PAN)],
                equities=[
                    Equity(
                        name="HDFC Bank Ltd",
                        isin=HDFC,
                        num_shares=Decimal("6"),
                        price=Decimal("1000"),
                        value=Decimal("6000"),
                        symbol="HDFCBANK",
                        exchange="NSE",
                    )
                ],
                mutual_funds=[],
                bonds=[],
            )
        ],
    )
    cfg, conn = setup(tmp_path)
    prev, res = import_file(conn, cfg, cas_spec("nsdl-short", cas))
    assert prev.accounts[0].listing_complete is False
    assert any(
        ("not complete" in w.lower() or "unreadable" in w.lower() or "add up" in w.lower())
        for w in prev.warnings
    ), prev.warnings
    (stored,) = conn.execute("SELECT complete FROM statement_account_lists").fetchall()
    assert stored["complete"] == 0
    conn.close()


# 8. Import preview does not count opening balances that add nothing as new.
def test_preview_does_not_count_already_counted_rows_as_new(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    import_file(
        conn,
        cfg,
        {
            "raw": zerodha_file(
                [("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1")]
            ),
            "name": "tradebook.csv",
        },
    )
    summary = summary_cas_model(
        "2025-03-31",
        [{"folio": "12345678/90", "schemes": [{"close": 100, "cost": 1000}]}],
    )
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=summary
    ):
        prev = preview_import(conn, b"%PDF-1.4 summary-zero", "summary.pdf")
    assert prev.diff_events
    assert all(d.quantity == D(0) for d in prev.diff_events)
    assert prev.new_count == 0
    conn.close()


# 9. Bonus credits: sale-date FY, two brokers' short credit note, price without amount, OFFMKT/IDT.
def _bonus_credit(w: World, acc: int, inst: int, on: str, qty: str, *, narration: str = "Bonus Issue") -> int:
    return w.event(
        acc,
        inst,
        "TRANSFER_IN",
        on,
        qty,
        "0",
        detail={
            "cdsl_depository_txn": True,
            "narration": narration,
            "description": narration,
            "cost_known": True,
            "acquired_known": True,
        },
    )


def _bonus_action(w: World, inst: int, *, ex: str = "2025-06-01", record: str = "2025-06-01", allotment: str = "2025-06-01") -> int:
    with write_tx(w.conn):
        return int(
            w.conn.execute(
                "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, record_date, "
                "allotment_date, ratio_num, ratio_den, source, created_at) "
                "VALUES (?, 'BONUS', ?, ?, ?, '1', '1', 'manual', '2026-01-01')",
                (inst, ex, record, allotment),
            ).lastrowid
        )


def test_bonus_warning_uses_the_sale_years_rule_not_the_credit_date(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        w.buy(w.acc_a, inst, "2022-02-01", "100", "20000")
        _bonus_credit(w, w.acc_a, inst, "2022-04-05", "100")
        w.sell(w.acc_a, inst, "2022-03-15", "100", "10000")
        ledger = load_ledger(w.conn, as_of=date(2022, 4, 6))
        gains = realized_gains(ledger, "2021-22", PAN_A)
        (row,) = gains.rows
        assert row.gain == D("-10000.00")
        assert row.bonus_stripping_pending is False
        assert row.bonus_stripping_note is None
    finally:
        w.conn.close()


def test_two_brokers_with_short_demat_bonus_credit_get_a_note(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        broker2 = w.account(PAN_A, "B2")
        demat = w.account(PAN_A, "D1")
        with write_tx(w.conn):
            w.conn.execute("UPDATE accounts SET institution = 'CDSL' WHERE id = ?", (demat,))
        w.buy(w.acc_a, inst, "2025-05-10", "100", "20000")
        w.buy(broker2, inst, "2025-05-10", "50", "10000")
        _bonus_action(w, inst)
        _bonus_credit(w, demat, inst, "2025-06-03", "100")
        ledger = load_ledger(w.conn, as_of=date(2025, 6, 4))
        rep = replay_lots(ledger)
        assert sum((lot.remaining_units for lot in rep.open_lots), D(0)) == D(300)
        notes = statement_bonus_difference_notes(ledger, rep)
        assert any("50" in note and "statement" in note.lower() for note in notes), notes
    finally:
        w.conn.close()


def test_price_without_amount_on_cdsl_bonus_row_works_out_the_amount(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        credit = _bonus_credit(w, w.acc_a, inst, "2025-06-03", "100")
        body = edit_event(w.conn, credit, price="15")
        assert body["amount"] == "1500.00", body
        assert body["price"] == "15.00", body
    finally:
        w.conn.close()


@pytest.mark.parametrize(
    "narration",
    ["OFFMKT CR BONUS BROKING", "OFF MKT BONUS SEC", "IDT-CR BONUS SEC"],
)
def test_offmkt_and_idt_bonus_wordings_are_not_bonus_credits(narration: str) -> None:
    assert is_bonus_credit({"narration": narration}) is False
