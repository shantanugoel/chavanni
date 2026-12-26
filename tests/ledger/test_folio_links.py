"""Broker to fund folio links, fund overlap, same-day dates and fixed order.

All PANs, names and statements are made up. Expected figures are worked out by hand.
"""

from __future__ import annotations

import contextlib
import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import FileType, TransactionType

from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.account_links import account_links, set_account_link
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.ledger.quality import POSSIBLE_DOUBLE_COUNT, holding_quality
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.tax.gains import realized_gains
from tests.ledger.test_settlement_cut_points import _detailed_cas, cas_spec
from tests.support.corporate_action_world import PAN_A, World
from tests.support.statement_import_helpers import (
    PAN,
    SUMMARY_ISIN,
    chavanni_file,
    setup,
    summary_cas_model,
    zerodha_file,
)

D = Decimal
FY = "2025-26"


def _tradebook_file(
    rows: list[tuple[str, str, str, str, str, str, str]], *, segment: str = "MF"
) -> bytes:
    header = "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
    return header.encode() + b"".join(
        f"{sym},{isin},{day},NSE,{segment},{side},{qty},{price},{tid}\n".encode()
        for sym, isin, day, side, qty, price, tid in rows
    )


def _app_import(conn, cfg, spec: dict, *, include_conflicts: bool = False):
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
        answers = {
            g.group_key: spec.get("answer", "add")
            for g in prev.depository_groups
            if g.needs_answer
        }
        res = commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations=pans,
            depository_answers=answers,
            include_conflicts=include_conflicts,
        )
    return prev, res


_DETAILED_SEQ = [0]


def _detailed(
    transactions: list[tuple[str, TransactionType, int, int]],
    *,
    close: int,
    statement: str = "2025-04-30",
    folio: str = "12345678/90",
) -> dict:
    _DETAILED_SEQ[0] += 1
    return cas_spec(
        f"detailed-{_DETAILED_SEQ[0]}-{statement}-{folio}-{len(transactions)}",
        _detailed_cas(
            statement,
            folio,
            [(day, tt, qty, amount, amount // qty if qty else 0) for day, tt, qty, amount in transactions],
            close=close,
            nav=20,
            cost=close * 10,
        ),
    )


def _fund_summary(conn) -> tuple[Decimal, Decimal | None, list, list]:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    rows = [h for h in compute_holdings(ledger, rep, pan=PAN) if h.isin == SUMMARY_ISIN]
    units = sum((h.units for h in rows), D(0))
    cost = (
        sum((h.cost_basis for h in rows if h.cost_basis is not None), D(0))
        if rows and all(h.cost_known for h in rows)
        else None
    )
    return units, cost, rep.unmatched_disposals, rep


def _choose_folio_link(conn, folio_ext: str | None = None) -> None:
    """Choose the broker to fund-folio link in Settings (no automatic links)."""
    ledger = load_ledger(conn)
    broker = next(
        a.id
        for a in ledger.accounts.values()
        if a.kind == "broker" or (a.kind == "demat" and a.institution == "Zerodha")
    )
    folios = [a for a in ledger.accounts.values() if a.kind == "mf_folio"]
    folio = next(
        (a for a in folios if folio_ext is None or a.external_id == folio_ext), folios[0]
    )
    inst = next(i.id for i in ledger.instruments.values() if i.isin == SUMMARY_ISIN)
    set_account_link(conn, broker, folio.id, instrument_id=inst)


# --------------------------------------------------------------------------------------
# Point 1: detailed CAS first, then a tradebook with the same purchase and a later sale
# --------------------------------------------------------------------------------------


def test_detailed_cas_then_tradebook_sale_uses_linked_folio_in_both_orders(tmp_path: Path):
    cas = _detailed(
        [("2025-02-05", TransactionType.PURCHASE, 100, 1000)], close=100
    )
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    for idx, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / f"order{idx}")
        for j in order:
            _app_import(conn, cfg, [cas, trade][j])
        # Nothing is linked until the folio is chosen in Settings; with the choice it applies.
        _choose_folio_link(conn)
        units, cost, unmatched, _rep = _fund_summary(conn)
        assert units == D("70"), order
        assert cost == D("700"), order
        assert not unmatched, order
        gains = realized_gains(load_ledger(conn), FY, PAN)
        assert [(r.units, r.gain, r.term) for r in gains.rows] == [
            (D("30"), D("60.00"), "STCG")
        ], order
        rows = [r for r in compute_reconcile(load_ledger(conn)) if r.isin == SUMMARY_ISIN]
        assert all(r.status == "match" for r in rows), (order, rows)
        conn.close()


def test_folio_already_redeemed_and_tradebook_has_one_sale(tmp_path: Path):
    cas = _detailed(
        [
            ("2025-02-05", TransactionType.PURCHASE, 100, 1000),
            ("2025-03-10", TransactionType.REDEMPTION, 40, 480),
        ],
        close=60,
        statement="2025-04-30",
    )
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-03-10", "sell", "40", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    for idx, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / f"part{idx}")
        for j in order:
            _app_import(conn, cfg, [cas, trade][j])
        _choose_folio_link(conn)
        units, cost, unmatched, rep = _fund_summary(conn)
        assert units == D("60"), order
        assert cost == D("600"), order
        assert not unmatched, order
        closed = [m for m in rep.closed_matches if m.sell_event_type in ("SELL", "REDEMPTION")]
        assert sum(m.units for m in closed) == D("40"), order
        assert sum(m.sale_amount for m in closed) == D("480"), order
        conn.close()

    # A switch-out in the folio and the tradebook sale of the same day and units is one sale too.
    cas_switch = cas_spec(
        "switch",
        _detailed_cas(
            "2025-04-30",
            "12345678/90",
            [
                ("2025-02-05", TransactionType.PURCHASE, 100, 1000, 10),
                ("2025-03-10", TransactionType.SWITCH_OUT, 40, 480, 12),
            ],
            close=60,
            nav=20,
            cost=600,
        ),
    )
    cfg, conn = setup(tmp_path / "switch")
    _app_import(conn, cfg, cas_switch)
    _app_import(conn, cfg, trade)
    _choose_folio_link(conn)
    units, cost, unmatched, rep = _fund_summary(conn)
    assert units == D("60") and cost == D("600") and not unmatched
    assert sum(
        m.units for m in rep.closed_matches if m.sell_event_type in ("SELL", "SWITCH_OUT")
    ) == D("40")
    conn.close()


def test_two_folios_with_same_purchase_are_not_proven_and_data_health_asks(tmp_path: Path):
    first = _detailed(
        [("2025-02-05", TransactionType.PURCHASE, 100, 1000)],
        close=0,
        statement="2025-04-30",
        folio="12345678/90",
    )
    second = _detailed(
        [("2025-02-05", TransactionType.PURCHASE, 100, 1000)],
        close=100,
        statement="2025-04-30",
        folio="12345678/91",
    )
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    cfg, conn = setup(tmp_path)
    _app_import(conn, cfg, first)
    _app_import(conn, cfg, second, include_conflicts=True)
    _app_import(conn, cfg, trade)
    ledger = load_ledger(conn)
    broker = next(
        a.id for a in ledger.accounts.values() if a.institution == "Zerodha"
    )
    inst = next(i.id for i in ledger.instruments.values() if i.isin == SUMMARY_ISIN)
    assert ledger.folio_links == {}
    units, _cost, unmatched, _rep = _fund_summary(conn)
    assert units == D("200")
    assert [u.units for u in unmatched] == [D("30")]
    health = build_data_health(ledger, conn, cfg, pan=PAN, today=date(2026, 12, 18))
    item = next(i for i in health["items"] if i["code"] == "folio_link_unverified")
    assert "12345678/90" in (item["explanation"] or "") and "12345678/91" in (item["explanation"] or "")
    assert "Zerodha" in (item["detail"] or "")
    assert f"account={broker}" in (item["link_path"] or "")
    assert f"instrument={inst}" in (item["link_path"] or "")
    conn.close()


def test_include_conflicts_keeps_both_rows(tmp_path: Path):
    cas = _detailed([("2025-02-05", TransactionType.PURCHASE, 100, 1000)], close=100)
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    cfg, conn = setup(tmp_path)
    _app_import(conn, cfg, cas)
    _app_import(conn, cfg, trade, include_conflicts=True)
    units, _cost, _unmatched, _rep = _fund_summary(conn)
    assert units == D("170")
    conn.close()


def test_tradebook_zero_price_keeps_known_cost(tmp_path: Path):
    cas = _detailed([("2025-02-05", TransactionType.PURCHASE, 100, 1000)], close=100)
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "0.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    cfg, conn = setup(tmp_path)
    _app_import(conn, cfg, cas)
    _app_import(conn, cfg, trade)
    _choose_folio_link(conn)
    units, cost, _unmatched, _rep = _fund_summary(conn)
    assert units == D("70")
    assert cost == D("700")
    conn.close()


def test_later_summary_cas_does_not_double_or_remove_units(tmp_path: Path):
    cas = _detailed([("2025-02-05", TransactionType.PURCHASE, 100, 1000)], close=100)
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    summary = cas_spec(
        "summary",
        summary_cas_model(
            "2025-06-16",
            [{"folio": "12345678/90", "schemes": [{"close": 70, "cost": 700}]}],
        ),
    )
    for idx, order in enumerate([(0, 1, 2), (2, 0, 1), (0, 2, 1)]):
        cfg, conn = setup(tmp_path / f"sum{idx}")
        for j in order:
            _app_import(conn, cfg, [cas, trade, summary][j])
        _choose_folio_link(conn)
        units, _cost, _unmatched, _rep = _fund_summary(conn)
        assert units == D("70"), order
        conn.close()


def test_undo_either_file_and_archive_round_trip(tmp_path: Path):
    cas = _detailed([("2025-02-05", TransactionType.PURCHASE, 100, 1000)], close=100)
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    cfg, conn = setup(tmp_path / "undo")
    _, cas_res = _app_import(conn, cfg, cas)
    _, trade_res = _app_import(conn, cfg, trade)
    # Without a choice the sale is unmatched and the folio keeps its 100 units.
    assert _fund_summary(conn)[0] == D("100")
    _choose_folio_link(conn)
    assert _fund_summary(conn)[0] == D("70")

    reverse_import(conn, trade_res.import_file_id)
    assert _fund_summary(conn)[0] == D("100")
    _app_import(conn, cfg, trade)
    assert _fund_summary(conn)[0] == D("70")

    # Archive keeps the chosen link and the same figures.
    archive = export_ledger_archive(conn)
    cfg2, conn2 = setup(tmp_path / "archive")
    prev = preview_import(conn2, archive, "ledger.zip")
    commit_import(conn2, cfg2, prev, archive)
    ledger2 = load_ledger(conn2)
    assert ledger2.folio_links
    assert _fund_summary(conn2)[0] == D("70")
    conn2.close()

    reverse_import(conn, cas_res.import_file_id)
    assert _fund_summary(conn)[0] == D("70")
    conn.close()

def test_user_chosen_fund_folio_link_in_settings_applies_a_sale(tmp_path: Path):
    w = World(tmp_path)
    try:
        broker = w.account(PAN_A, "ZERODHA-PRIMARY")
        with write_tx(w.conn):
            w.conn.execute(
                "UPDATE accounts SET kind = 'demat', institution = 'Zerodha' WHERE id = ?",
                (broker,),
            )
        with write_tx(w.conn):
            folio = int(
                w.conn.execute(
                    "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                    "VALUES ('mf_folio', 'PPFAS Mutual Fund', '12345678/90', ?, '2026-01-01')",
                    (PAN_A,),
                ).lastrowid
            )
        inst = w.instrument("mutual_fund", "PPFAS Flexi Cap", SUMMARY_ISIN)
        w.buy(folio, inst, "2025-02-05", "100", "1000")
        w.sell(broker, inst, "2025-05-10", "30", "360")
        ledger = load_ledger(w.conn)
        assert _fund_summary_for(w.conn, inst) == (D("100"), D("0"))
        set_account_link(w.conn, broker, folio, instrument_id=inst)
        ledger = load_ledger(w.conn)
        assert account_links(ledger).folio_of(broker, inst) == folio
        rep = replay_lots(ledger)
        assert sum(lot.remaining_units for lot in rep.open_lots if lot.instrument_id == inst) == D("70")
        assert sum(m.units for m in rep.closed_matches if m.instrument_id == inst) == D("30")
        # A broker account still keeps its demat link beside the folio link.
        demat = w.account(PAN_A, "D001")
        with write_tx(w.conn):
            w.conn.execute(
                "UPDATE accounts SET kind = 'demat', institution = 'CDSL' WHERE id = ?",
                (demat,),
            )
        set_account_link(w.conn, broker, demat)
        ledger = load_ledger(w.conn)
        links = account_links(ledger)
        assert links.demat_of(broker) == demat
        assert links.folio_of(broker, inst) == folio
    finally:
        w.conn.close()


def _fund_summary_for(conn, inst_id: int) -> tuple[Decimal, Decimal]:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return (
        sum((lot.remaining_units for lot in rep.open_lots if lot.instrument_id == inst_id), D(0)),
        sum((m.units for m in rep.closed_matches if m.instrument_id == inst_id), D(0)),
    )


# --------------------------------------------------------------------------------------
# Point 2: fund merged into one already held, only a statement shows the new units
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("linked", [False, True])
def test_fund_statement_into_existing_fund_units_and_warning(tmp_path: Path, linked: bool):
    w = World(tmp_path)
    try:
        broker = w.account(PAN_A, "ZERODHA-PRIMARY")
        with write_tx(w.conn):
            w.conn.execute(
                "UPDATE accounts SET kind = 'demat', institution = 'Zerodha' WHERE id = ?",
                (broker,),
            )
        inst = w.instrument("mutual_fund", "Fund B", SUMMARY_ISIN)
        w.buy(broker, inst, "2021-01-10", "100", "1000")
        # A summary CAS of the folio says 157.6 (100 already held + 57.6 new).
        cas = cas_spec(
            "summary",
            summary_cas_model(
                "2025-06-16",
                [{"folio": "12345678/90", "schemes": [{"close": 157.6, "cost": 1576, "isin": SUMMARY_ISIN}]}],
                pan=PAN_A,
            ),
        )
        cas["pan"] = PAN_A
        _app_import(w.conn, w.cfg, cas)
        ledger = load_ledger(w.conn)
        rep = replay_lots(ledger)
        folio = next(
            a.id for a in ledger.accounts.values() if a.kind == "mf_folio"
        )
        if linked:
            set_account_link(w.conn, broker, folio, instrument_id=inst)
            ledger = load_ledger(w.conn)
            rep = replay_lots(ledger)
        units = sum(lot.remaining_units for lot in rep.open_lots if lot.instrument_id == inst)
        assert units == (D("157.6") if linked else D("257.6"))
        rows = [r for r in compute_reconcile(ledger) if r.isin == SUMMARY_ISIN]
        if linked:
            assert [r.status for r in rows] == ["match"]
            h = next(h for h in compute_holdings(ledger, rep, pan=PAN_A) if h.isin == SUMMARY_ISIN)
            q = holding_quality(ledger, h, replay=rep)
            assert POSSIBLE_DOUBLE_COUNT not in q.codes
        else:
            assert [r.status for r in rows] == ["can't compare"]
            assert "PPFAS" in rows[0].note and "Zerodha" in rows[0].note
            h = next(h for h in compute_holdings(ledger, rep, pan=PAN_A) if h.isin == SUMMARY_ISIN)
            q = holding_quality(ledger, h, replay=rep)
            assert POSSIBLE_DOUBLE_COUNT in q.codes
            reason = next(r for r in q.reasons if r.code == POSSIBLE_DOUBLE_COUNT)
            assert reason.detail and "Zerodha" in reason.detail
            assert h.quality_note
    finally:
        w.conn.close()


# --------------------------------------------------------------------------------------
# Point 3: statements of two demats on different dates
# --------------------------------------------------------------------------------------


def _dem_cas(
    day: str, client: str, qty: int, *, file_type=FileType.CDSL, dp: str = "12081600"
) -> dict:
    from tests.support.statement_import_helpers import demat_cas_model

    return cas_spec(
        f"cas-{day}-{client}",
        demat_cas_model(
            day,
            [
                {
                    "client_id": client,
                    "dp_id": dp,
                    "type": "NSDL Demat Account" if file_type == FileType.NSDL else "CDSL Demat Account",
                    "equities": [("INE040A01034", "HDFC Bank Ltd", qty, 100)] if qty else [],
                }
            ],
            file_type=file_type,
        ),
    )


def test_two_demats_different_dates_with_a_move_are_cannot_compare(tmp_path: Path):
    specs = [
        {
            "raw": zerodha_file(
                [("HDFCBANK", "INE040A01034", "2025-05-20", "buy", "30", "100.00", "T1")]
            ),
            "name": "tradebook.csv",
        },
        _dem_cas("2025-06-10", "11111111", 30),
        _dem_cas("2025-06-20", "22222222", 10, file_type=FileType.NSDL),
    ]
    cfg, conn = setup(tmp_path)
    for spec in specs:
        _app_import(conn, cfg, spec)
    ledger = load_ledger(conn)
    rows = [r for r in compute_reconcile(ledger) if r.isin == "INE040A01034"]
    assert rows and all(r.status == "can't compare" for r in rows), rows
    conn.close()


# --------------------------------------------------------------------------------------
# Point 4: fixed same-day order independent of import order
# --------------------------------------------------------------------------------------


def _csv_two_buys(rows: list[tuple[str, str]]) -> bytes:
    data = [
        ("Broker · Z001", PAN, "demat", SUMMARY_ISIN, "FUND", "Fund One", "BUY", "2025-02-05", "100", "0", price, "0")
        for price, _tid in rows
    ]
    return chavanni_file(data)


def test_two_same_day_purchases_order_independent_of_import_order(tmp_path: Path):
    # Two purchases of one day at different prices in one file; the row order decides, and the
    # sale's cost does not depend on whether the sale or the purchases were imported first.
    def buys(first_price: str, second_price: str, *, times: bool = False, ids: bool = False) -> bytes:
        if times:
            header = "symbol,isin,order_execution_time,exchange,segment,trade_type,quantity,price,trade_id\n"
            times_s = ["2025-02-05T10:00:00", "2025-02-05T09:15:00"]
            prices = ["20.00", "10.00"]
            rows = [
                f"FUND,{SUMMARY_ISIN},{times_s[idx]},NSE,MF,buy,100,{prices[idx]},\n"
                for idx in range(2)
            ]
            return header.encode() + "".join(rows).encode()
        header = "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
        rows = []
        for idx, price in enumerate((first_price, second_price)):
            tid = ("T2" if idx == 0 else "T1") if ids else ""
            rows.append(f"FUND,{SUMMARY_ISIN},2025-02-05,NSE,MF,buy,100,{price},{tid}\n")
        return header.encode() + "".join(rows).encode()

    sale = {
        "raw": _tradebook_file(
            [("FUND", SUMMARY_ISIN, "2025-05-10", "sell", "100", "30.00", "S2")]
        ),
        "name": "sale.csv",
    }
    cases = [
        # No time/id: fixed content key (price/units/amount...) decides, in both row orders.
        (buys("10.00", "20.00"), "1000"),
        (buys("20.00", "10.00"), "1000"),
        # Earlier trade time wins even when the row order puts it second.
        (buys("20.00", "10.00", times=True), "1000"),
        # With no time, trade id T1 (price 10) sorts before T2 (price 20).
        (buys("20.00", "10.00", ids=True), "1000"),
    ]
    for c_idx, (raw, expected_cost) in enumerate(cases):
        purchase = {"raw": raw, "name": f"buys{c_idx}.csv"}
        results = []
        for idx, order in enumerate([(0, 1), (1, 0)]):
            cfg, conn = setup(tmp_path / f"c{c_idx}o{idx}")
            for j in order:
                _app_import(conn, cfg, [purchase, sale][j])
            ledger = load_ledger(conn)
            gains = realized_gains(ledger, FY, PAN)
            row = next(r for r in gains.rows if r.instrument_id == next(iter(ledger.instruments)))
            results.append((row.actual_cost, row.gain))
            # Undo everything and import again in the same order: the same figure.
            for r in list(conn.execute("SELECT id FROM import_files ORDER BY id")):
                reverse_import(conn, int(r["id"]))
            for j in order:
                _app_import(conn, cfg, [purchase, sale][j])
            ledger = load_ledger(conn)
            gains = realized_gains(ledger, FY, PAN)
            row = next(r for r in gains.rows if r.instrument_id == next(iter(ledger.instruments)))
            assert (row.actual_cost, row.gain) == results[-1], (c_idx, order, row)
            conn.close()
        assert len(set(results)) == 1, (c_idx, results)
        assert results[0][0] == D(expected_cost), (c_idx, results)


def test_two_folios_one_sold_are_not_linked_and_keep_their_units(tmp_path: Path):
    first = _detailed(
        [
            ("2025-02-05", TransactionType.PURCHASE, 100, 1000),
            ("2025-03-10", TransactionType.REDEMPTION, 40, 480),
        ],
        close=60,
        statement="2025-04-30",
        folio="12345678/90",
    )
    second = _detailed(
        [("2025-02-05", TransactionType.PURCHASE, 100, 1000)],
        close=100,
        statement="2025-04-30",
        folio="12345678/91",
    )
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-03-10", "sell", "40", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    cfg, conn = setup(tmp_path)
    _app_import(conn, cfg, first)
    _app_import(conn, cfg, second, include_conflicts=True)
    _app_import(conn, cfg, trade)
    ledger = load_ledger(conn)
    assert ledger.folio_links == {}
    units, _cost, _unmatched, rep = _fund_summary(conn)
    assert units == D("160")
    assert sum(m.units for m in rep.closed_matches) == D("40")
    conn.close()


def test_fund_in_one_folio_statement_counts_the_new_units_once(tmp_path: Path):
    w = World(tmp_path)
    try:
        with write_tx(w.conn):
            folio = int(
                w.conn.execute(
                    "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                    "VALUES ('mf_folio', 'PPFAS Mutual Fund', '12345678/90', ?, '2026-01-01')",
                    (PAN_A,),
                ).lastrowid
            )
        inst = w.instrument("mutual_fund", "Fund B", SUMMARY_ISIN)
        w.buy(folio, inst, "2021-01-10", "100", "1000")
        cas = cas_spec(
            "summary",
            summary_cas_model(
                "2025-06-16",
                [{"folio": "12345678/90", "schemes": [{"close": 157.6, "cost": 1576, "isin": SUMMARY_ISIN}]}],
                pan=PAN_A,
            ),
        )
        cas["pan"] = PAN_A
        _app_import(w.conn, w.cfg, cas)
        ledger = load_ledger(w.conn)
        rep = replay_lots(ledger)
        assert sum(lot.remaining_units for lot in rep.open_lots if lot.instrument_id == inst) == D("157.6")
        h = next(h for h in compute_holdings(ledger, rep, pan=PAN_A) if h.isin == SUMMARY_ISIN)
        assert POSSIBLE_DOUBLE_COUNT not in holding_quality(ledger, h, replay=rep).codes
    finally:
        w.conn.close()


def test_manual_same_day_rows_use_a_fixed_order_and_editing_keeps_the_place(tmp_path: Path):
    # Same two hand-entered buys in either entry order sell the cheaper row first.
    results = []
    for idx, prices in enumerate([("10", "20"), ("20", "10")]):
        w = World(tmp_path / f"order{idx}")
        try:
            inst = w.instrument("mutual_fund", "Fund One", SUMMARY_ISIN)
            for price in prices:
                w.event(
                    w.acc_a,
                    inst,
                    "BUY",
                    "2025-02-05",
                    "100",
                    str(D(price) * 100),
                    detail={},
                )
            w.sell(w.acc_a, inst, "2025-05-10", "100", "3000")
            ledger = load_ledger(w.conn)
            (row,) = realized_gains(ledger, FY, PAN_A).rows
            results.append((row.actual_cost, row.gain))
        finally:
            w.conn.close()
    assert results[0] == results[1] == (D("1000.00"), D("2000.00"))

    # Editing the first (cheaper) buy to a larger amount keeps its place ahead of the other row.
    w = World(tmp_path / "edit")
    try:
        inst = w.instrument("mutual_fund", "Fund One", SUMMARY_ISIN)
        first = w.event(w.acc_a, inst, "BUY", "2025-02-05", "100", "1000", detail={})
        w.event(w.acc_a, inst, "BUY", "2025-02-05", "100", "2000", detail={})
        w.sell(w.acc_a, inst, "2025-05-10", "100", "3000")
        edit_event(w.conn, first, amount="3000", price="30")
        ledger = load_ledger(w.conn)
        (row,) = realized_gains(ledger, FY, PAN_A).rows
        # Current row values decide (content key, smaller amount first); editing changes the sale.
        assert (row.actual_cost, row.gain) == (D("2000.00"), D("1000.00"))
        edit_event(w.conn, first + 1, amount="1000", price="10")
        ledger = load_ledger(w.conn)
        (row2,) = realized_gains(ledger, FY, PAN_A).rows
        # Editing the second row to ₹1,000 leaves the ₹1,000 row as the smaller one sold first.
        assert (row2.actual_cost, row2.gain) == (D("1000.00"), D("2000.00"))
    finally:
        w.conn.close()


# --------------------------------------------------------------------------------------
# Review A/B fixes (issue #138 batch 8, round 2)
# --------------------------------------------------------------------------------------


def _demat_cas(day: str, client: str, qty: int, *, file_type=FileType.CDSL, dp: str = "12081600") -> dict:
    from tests.support.statement_import_helpers import demat_cas_model

    return cas_spec(
        f"dem-{day}-{client}-{file_type}",
        demat_cas_model(
            day,
            [
                {
                    "client_id": client,
                    "dp_id": dp,
                    "type": "NSDL Demat Account" if file_type == FileType.NSDL else "CDSL Demat Account",
                    "mutual_funds": [{"units": qty, "isin": SUMMARY_ISIN}] if qty else [],
                }
            ],
            file_type=file_type,
        ),
    )


def test_demat_units_are_not_folio_units_and_link_is_not_proven(tmp_path: Path):
    det = _detailed(
        [("2025-06-02", TransactionType.PURCHASE, 100, 1000)],
        close=100,
        statement="2025-06-30",
    )
    tb = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-06-02", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-08-05", "buy", "100", "11.00", "T2"),
            ]
        ),
        "name": "tb.csv",
    }
    demat = _demat_cas("2025-11-30", "11111111", 100)
    summ = cas_spec(
        "sum",
        summary_cas_model(
            "2025-11-30", [{"folio": "12345678/90", "schemes": [{"close": 200, "cost": 2000, "isin": SUMMARY_ISIN}]}]
        ),
    )
    units_by_first = []
    for idx, order in enumerate([(0, 1, 2, 3), (1, 0, 2, 3)]):
        cfg, conn = setup(tmp_path / f"a1{idx}")
        for j in order:
            _app_import(conn, cfg, [det, tb, demat, summ][j])
        ledger = load_ledger(conn)
        assert ledger.folio_links == {}
        units_by_first.append(_fund_summary(conn)[0])
        rows = [r for r in compute_reconcile(ledger) if r.isin == SUMMARY_ISIN]
        folio_row = next(r for r in rows if "12345678/90" in r.account_label)
        assert folio_row.status != "match"
        # Main gives 300 when the detailed CAS comes first; the tradebook-first order can double
        # count in main (400) but never loses units as the broad link did (200).
        assert units_by_first[-1] >= D("300")
        conn.close()
    assert units_by_first[0] == D("300")
    assert units_by_first[1] == D("400")


def test_chosen_link_is_not_used_when_demat_data_contradicts_it(tmp_path: Path):
    det = _detailed(
        [("2025-06-02", TransactionType.PURCHASE, 100, 1000)], close=100, statement="2025-06-30"
    )
    tb = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-06-02", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-08-05", "buy", "100", "11.00", "T2"),
                ("PPFAS", SUMMARY_ISIN, "2025-10-10", "sell", "100", "15.00", "T3"),
            ]
        ),
        "name": "tb.csv",
    }
    demat = _demat_cas("2025-09-30", "11111111", 100)
    summ = cas_spec(
        "sum",
        summary_cas_model(
            "2025-10-31", [{"folio": "12345678/90", "schemes": [{"close": 100, "cost": 1000, "isin": SUMMARY_ISIN}]}]
        ),
    )
    cfg, conn = setup(tmp_path)
    for spec in (det, tb, demat, summ):
        _app_import(conn, cfg, spec)
    ledger = load_ledger(conn)
    inst = next(i.id for i in ledger.instruments.values() if i.isin == SUMMARY_ISIN)
    broker = next(a.id for a in ledger.accounts.values() if a.institution == "Zerodha")
    folio = next(a.id for a in ledger.accounts.values() if a.kind == "mf_folio")
    # Even a stored choice cannot turn demat units into folio units.
    set_account_link(conn, broker, folio, instrument_id=inst)
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    gains = realized_gains(ledger, FY, PAN)
    (row,) = gains.rows
    assert row.gain == D("400.00")
    assert sum((lot.remaining_cost for lot in rep.open_lots if lot.instrument_id == inst), D(0)) == D("1000.00")
    assert account_links(ledger).folio_of(broker, inst) is None
    assert account_links(ledger).folio_choice_blocked(broker, inst)
    folio_row = next(
        r for r in compute_reconcile(ledger) if r.isin == SUMMARY_ISIN and "12345678/90" in r.account_label
    )
    assert folio_row.status == "match"
    health = build_data_health(ledger, conn, cfg, pan=PAN, today=date(2026, 12, 18))
    item = next(i for i in health["items"] if i["code"] == "folio_link_unverified")
    assert "can't be used" in (item["explanation"] or "")
    assert "demat" in (item["explanation"] or "")
    conn.close()


def test_random_folio_links_with_demats_second_folios_and_keep_both() -> None:
    """Randomised ledgers checked against a separate per-account FIFO calculator.

    Covers two funds, a broker, two demats (to keep the broker's demat unknown), two folios for
    X and one for Y, stored and proven folio choices, demat contradiction, normal duplicate
    broker/folio sales and kept-both sales. Purchases fall on distinct days so FIFO order is
    the acquisition date; all purchases precede sales.
    """
    import random
    from collections import defaultdict, deque

    from tests.ledger.test_unknown_date_order import Book

    D = Decimal

    for seed in range(24):
        rng = random.Random(f"folio-links-{seed}")
        b = Book()
        broker = b.account("Z001", kind="broker", institution="Zerodha")
        demat1 = b.account("1208160011111111", kind="demat", institution="CDSL")
        demat2 = b.account("1208160022222222", kind="demat", institution="CDSL")
        fx1 = b.account("111/1", kind="mf_folio", institution="Test AMC")
        fx2 = b.account("222/2", kind="mf_folio", institution="Test AMC")
        fy1 = b.account("333/3", kind="mf_folio", institution="Test AMC")
        from dataclasses import replace as dc_replace

        x = b.instrument(kind="mutual_fund", name="Fund X")
        y = b.instrument(kind="mutual_fund", name="Fund Y")
        # The Book helper makes instruments with a default equity ISIN; replace with fund details.
        instruments = {
            x: dc_replace(
                b.instruments[x], kind="mutual_fund", isin="INF000Z01011", amfi_code="100001",
                name="Fund X", amc="Test AMC", category="Equity", sub_category="Flexi Cap",
            ),
            y: dc_replace(
                b.instruments[y], kind="mutual_fund", isin="INF000Z01022", amfi_code="100002",
                name="Fund Y", amc="Test AMC", category="Equity", sub_category="Flexi Cap",
            ),
        }
        b.instruments = instruments
        day = date(2025, 1, 2)
        purchases: list[tuple[int, int, int, int]] = []  # day, account, inst, qty
        accounts_by_fund = {
            x: [(broker, 60), (fx1, 50), (fx2, 40)],
            y: [(broker, 60), (fy1, 50)],
        }
        # Put a holding in a demat in two thirds of the seeds, for X and/or Y.
        if seed % 3 != 0:
            accounts_by_fund[x].append((rng.choice([demat1, demat2]), 30))
        if seed % 4 == 1:
            accounts_by_fund[y].append((rng.choice([demat1, demat2]), 30))
        for inst, rows in accounts_by_fund.items():
            for acc, base_qty in rows:
                for _ in range(2):
                    qty = base_qty + rng.randint(0, 9)
                    price = rng.randint(10, 80)
                    b.event(
                        "BUY", day.isoformat(), str(qty), str(qty * price),
                        acc=acc, inst=inst, price=str(price),
                    )
                    purchases.append((day.toordinal(), acc, inst, qty))
                    day += date.resolution * rng.choice([1, 2, 3])
        # Choices: stored or none; sometimes the second folio is chosen.
        stored: dict[tuple[int, int], int] = {}
        if seed % 5 != 0:
            target = rng.choice([fv for fv in (fx1, fx2)])
            stored[(broker, x)] = target
        if seed % 3 != 2:
            stored[(broker, y)] = fy1
        # Sales, including a same-day duplicate broker sale + folio redemption (some kept both).
        sale_day = date(2025, 11, 3)
        kept_both = seed % 2 == 0
        duplicate_x_folio = stored.get((broker, x)) or fx1
        duplicate_y_folio = stored.get((broker, y)) or fy1
        # One normal duplicate pair for X and one for Y on separate days.
        for inst, folio, qty in ((x, duplicate_x_folio, 3), (y, duplicate_y_folio, 2)):
            detail = {"kept_both_conflict": True} if kept_both else {}
            b.event(
                "SELL", sale_day.isoformat(), str(qty), str(qty * 300),
                acc=broker, inst=inst, price="300", detail=detail,
            )
            b.event(
                "REDEMPTION", sale_day.isoformat(), str(qty), str(qty * 250),
                acc=folio, inst=inst, price="250",
            )
            sale_day += date.resolution
        # Extra ordinary sales from each account (enough purchases were made above).
        b.event("SELL", (sale_day + date.resolution).isoformat(), "4", "2000", acc=broker, inst=x, price="500")
        b.event("REDEMPTION", (sale_day + date.resolution).isoformat(), "2", "900", acc=fx2, inst=x, price="450")
        b.event("REDEMPTION", (sale_day + date.resolution).isoformat(), "2", "800", acc=fy1, inst=y, price="400")
        # A second duplicate pair later with the other X folio (kept-both state opposite).
        later = sale_day + timedelta(days=5)
        b.event("SELL", later.isoformat(), "2", "600", acc=broker, inst=x, price="300")
        b.event("REDEMPTION", later.isoformat(), "2", "500", acc=fx1, inst=x, price="250")

        ledger = b.ledger()
        ledger.events = [e for e in ledger.events if e.instrument_id in (x, y)]
        ledger.instruments = {x: instruments[x], y: instruments[y]}
        ledger.folio_links = dict(stored)
        accounts = {a.id: a for a in ledger.accounts.values()}
        # Calculator: buy events all precede sales; map each account/fund to a queue.
        def demat_shows(
            inst: int,
            ledger=ledger,
            demat_ids=(demat1, demat2),
            accounts=accounts,
            broker=broker,
        ) -> bool:
            owner = accounts[broker].owner_pan
            return any(
                ev.account_id in demat_ids
                and ev.instrument_id == inst
                and abs(ev.quantity) > 0
                and accounts[ev.account_id].owner_pan == owner
                for ev in ledger.events
            )

        def valid_link(
            inst: int,
            demat_shows=demat_shows,
            stored=stored,
            broker=broker,
        ) -> int | None:
            if demat_shows(inst):
                return None
            return stored.get((broker, inst))

        dropped: set[int] = set()
        for inst in (x, y):
            folio = valid_link(inst)
            if folio is None:
                continue
            broker_sales = [
                ev for ev in ledger.events
                if ev.account_id == broker and ev.instrument_id == inst
                and ev.event_type == "SELL"
                and not ev.detail.get("kept_both_conflict")
            ]
            folio_sales = [
                ev for ev in ledger.events
                if ev.account_id == folio and ev.instrument_id == inst
                and ev.event_type == "REDEMPTION"
                and not ev.detail.get("kept_both_conflict")
            ]
            used_b: set[int] = set()
            for bev in broker_sales:
                if bev.id in used_b:
                    continue
                for fev in folio_sales:
                    if fev.id in dropped:
                        continue
                    if bev.trade_date == fev.trade_date and abs(bev.quantity) == abs(fev.quantity):
                        dropped.add(fev.id)
                        used_b.add(bev.id)
                        break
        queue_key: dict[tuple[int, int], tuple[int, int]] = {}
        for inst in (x, y):
            folio = valid_link(inst)
            for aid in (broker, fx1, fx2, fy1, demat1, demat2):
                key_a = (aid, inst)
                if folio is not None and aid in (broker, folio):
                    queue_key[key_a] = (folio, inst)
                else:
                    queue_key[key_a] = key_a
        lots: dict[tuple[int, int], deque] = defaultdict(deque)
        sales_cost: dict[int, Decimal] = defaultdict(lambda: D(0))
        events_sorted = sorted(
            [e for e in ledger.events if e.instrument_id in (x, y)],
            key=lambda e: (e.trade_date, 0 if e.event_type == "BUY" else 1, e.id),
        )
        for ev in events_sorted:
            key_q = queue_key[(ev.account_id, ev.instrument_id)]
            if ev.event_type == "BUY":
                q = abs(ev.quantity)
                lots[key_q].append([q, ev.amount / q if q else D(0)])
            elif ev.id in dropped:
                continue
            elif ev.event_type in ("SELL", "REDEMPTION"):
                left = abs(ev.quantity)
                q = left
                cost = D(0)
                while left > 0:
                    lot = lots[key_q][0]
                    take = min(left, lot[0])
                    lot[0] -= take
                    left -= take
                    cost += take * lot[1]
                    if lot[0] == 0:
                        lots[key_q].popleft()
                assert left == 0, (seed, ev.id, ev.account_id, ev.instrument_id)
                sales_cost[ev.instrument_id] += cost
        calc_held_units: dict[int, Decimal] = {x: D(0), y: D(0)}
        calc_held_cost: dict[int, Decimal] = {x: D(0), y: D(0)}
        for (_aid, inst), q in lots.items():
            for qty, unit_cost in q:
                calc_held_units[inst] += qty
                calc_held_cost[inst] += qty * unit_cost

        # Replay in several event orders; the figures must not depend on order.
        orders = [list(ledger.events), list(reversed(ledger.events))]
        for _ in range(2):
            shuffled = list(ledger.events)
            rng.shuffle(shuffled)
            orders.append(shuffled)
        for variant, evs in enumerate(orders):
            led = ledger
            led.events = evs
            led.memo.clear()
            rep = replay_lots(led)
            for inst in (x, y):
                units = sum((lot.remaining_units for lot in rep.open_lots if lot.instrument_id == inst), D(0))
                cost = sum((lot.remaining_cost for lot in rep.open_lots if lot.instrument_id == inst), D(0))
                sold = sum((m.cost_amount for m in rep.closed_matches if m.instrument_id == inst), D(0))
                assert units == calc_held_units[inst], (seed, variant, inst, units, calc_held_units[inst])
                assert cost == calc_held_cost[inst], (seed, variant, inst, cost, calc_held_cost[inst])
                assert sold == sales_cost[inst], (seed, variant, inst, sold, sales_cost[inst])


def test_mixed_timed_depository_rows_and_merger_never_crash():
    from dataclasses import replace as dc_replace

    from tests.ledger.test_unknown_date_order import Book

    b = Book()
    broker = b.account("Z001", kind="broker", institution="Zerodha")
    d1 = b.account("D001", kind="demat", institution="CDSL")
    d2 = b.account("D002", kind="demat", institution="CDSL")
    old = b.instrument(name="Old Ltd")
    new = b.instrument(name="New Ltd")
    b.event("BUY", "2025-06-02", "100", "1000", acc=broker, inst=old, price="10", detail={"order_execution_time": "09:30:00"})
    dep = {"cdsl_depository_txn": True, "narration": "Off Market Transfer"}
    b.event("TRANSFER_IN", "2025-06-02", "50", "0", acc=d1, inst=old, detail=dep)
    b.event("TRANSFER_OUT", "2025-07-01", "120", "0", acc=d1, inst=old, detail=dep)
    b.event("TRANSFER_IN", "2025-07-01", "120", "0", acc=d2, inst=old, detail=dep)
    b.event("TRANSFER_IN", "2025-06-03", "100", "0", acc=d1, inst=old, detail={"cdsl_depository_txn": True, "narration": "Market Purchase"})
    b.action(old, "MERGER", "2025-08-01", "1", "1")
    b.actions[old] = [dc_replace(b.actions[old][0], new_instrument_id=new)]
    ledger = b.ledger()
    rep = replay_lots(ledger)
    assert sum((lot.remaining_units for lot in rep.open_lots), D(0)) > 0
    # Saving a merger after a timed trade and a same-day depository credit also works.
    from chavanni.core.ledger.engine import compute_holdings

    assert compute_holdings(ledger, rep)


def test_saving_a_merger_with_timed_trade_and_depository_credit_returns_200(tmp_path: Path):
    w = World(tmp_path)
    try:
        old = w.instrument(name="Old Ltd", isin="INE000Z01011")
        new = w.instrument(name="New Ltd", isin="INE000Z01012")
        w.event(
            w.acc_a, old, "BUY", "2024-01-10", "100", "10000",
            detail={"order_execution_time": "2024-01-10T09:30:00"},
        )
        w.event(
            w.acc_a, old, "TRANSFER_IN", "2024-01-10", "20", "0",
            detail={"cdsl_depository_txn": True, "narration": "Off Market Transfer"},
        )
        with w.client() as client:
            r = client.post(
                "/api/corporate-actions",
                json={
                    "instrument_id": old,
                    "action_kind": "MERGER",
                    "ex_date": "2024-06-01",
                    "ratio_num": "1",
                    "ratio_den": "1",
                    "new_instrument_id": new,
                },
                headers={"Origin": "https://localhost"},
            )
            assert r.status_code == 200, r.text
            assert r.json()["status"] == "saved"
    finally:
        w.conn.close()


def test_unicode_superscript_refs_and_archive_values(tmp_path: Path):
    header = "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id,order_id,order_execution_time\n"
    raw = (
        header
        + f"FUND,{SUMMARY_ISIN},2025-02-05,NSE,MF,buy,100,10.00,T1,5²,2025-02-05T09:30:00\n"
        + f"FUND,{SUMMARY_ISIN},2025-05-10,NSE,MF,sell,30,12.00,T²,5²,2025-05-10T09:30:00\n"
    ).encode()
    cfg, conn = setup(tmp_path)
    _app_import(conn, cfg, {"raw": raw, "name": "tb.csv"})
    load_ledger(conn)
    units, cost, unmatched, _rep = _fund_summary(conn)
    assert units == D("70") and cost == D("700") and not unmatched
    conn.close()


def test_choosing_one_funds_folio_keeps_other_funds_choice(tmp_path: Path):
    w = World(tmp_path)
    try:
        broker = w.account(PAN_A, "Z001")
        folio_x = w.account(PAN_A, "FX")
        folio_y = w.account(PAN_A, "FY")
        with write_tx(w.conn):
            w.conn.execute(
                "UPDATE accounts SET kind = 'broker', institution = 'Zerodha' WHERE id = ?", (broker,)
            )
            for fid, ext in ((folio_x, "111/1"), (folio_y, "222/2")):
                w.conn.execute(
                    "UPDATE accounts SET kind = 'mf_folio', institution = 'Test AMC', external_id = ? WHERE id = ?",
                    (ext, fid),
                )
        x = w.instrument("mutual_fund", "Fund X", "INF000Z01011")
        y = w.instrument("mutual_fund", "Fund Y", "INF000Z01022")
        w.buy(folio_x, x, "2025-02-05", "100", "1000")
        w.buy(folio_y, y, "2025-02-05", "50", "1000")
        w.sell(broker, x, "2025-05-10", "30", "360")
        w.sell(broker, y, "2025-05-10", "20", "500")
        # Nothing is linked until chosen; choices are stored per fund independently.
        ledger = load_ledger(w.conn)
        assert ledger.folio_links == {}
        rep = replay_lots(ledger)
        assert not [m for m in rep.closed_matches if m.instrument_id in (x, y)]
        set_account_link(w.conn, broker, folio_x, instrument_id=x)
        set_account_link(w.conn, broker, folio_y, instrument_id=y)
        ledger = load_ledger(w.conn)
        links = account_links(ledger)
        assert links.folio_of(broker, x) == folio_x
        assert links.folio_of(broker, y) == folio_y
        assert ledger.folio_links == {(broker, x): folio_x, (broker, y): folio_y}
        rep = replay_lots(ledger)
        assert sum((m.units for m in rep.closed_matches if m.instrument_id == x), D(0)) == D("30")
        assert sum((m.units for m in rep.closed_matches if m.instrument_id == y), D(0)) == D("20")
        gains_x = realized_gains(ledger, FY, PAN_A).rows
        assert sorted(r.instrument_id for r in gains_x) == sorted([x, y])
        # Changing Y's choice leaves X's choice alone; clearing Y leaves both stored keys as expected.
        set_account_link(w.conn, broker, folio_y, instrument_id=y)
        ledger = load_ledger(w.conn)
        assert ledger.folio_links == {(broker, x): folio_x, (broker, y): folio_y}
        set_account_link(w.conn, broker, None, target_kind="folio", instrument_id=y)
        ledger = load_ledger(w.conn)
        assert ledger.folio_links == {(broker, x): folio_x}
        assert account_links(ledger).folio_of(broker, x) == folio_x
        assert account_links(ledger).folio_of(broker, y) is None
    finally:
        w.conn.close()

def test_keep_both_rows_are_never_merged_and_one_sale_pairs_once(tmp_path: Path):
    det = _detailed(
        [
            ("2025-06-02", TransactionType.PURCHASE, 100, 1000),
            ("2025-07-10", TransactionType.REDEMPTION, 40, 480),
            ("2025-07-10", TransactionType.REDEMPTION, 40, 480),
        ],
        close=20,
        statement="2025-07-31",
        folio="111/1",
    )
    tb = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-06-05", "buy", "40", "10.00", "B1"),
                ("PPFAS", SUMMARY_ISIN, "2025-07-10", "sell", "40", "12.00", "S1"),
            ]
        ),
        "name": "tb.csv",
    }
    cfg, conn = setup(tmp_path)
    _app_import(conn, cfg, det)
    _app_import(conn, cfg, tb, include_conflicts=True)
    ledger = load_ledger(conn)
    inst = next(i.id for i in ledger.instruments.values() if i.isin == SUMMARY_ISIN)
    broker = next(a.id for a in ledger.accounts.values() if a.institution == "Zerodha")
    folio = next(a.id for a in ledger.accounts.values() if a.kind == "mf_folio")
    set_account_link(conn, broker, folio, instrument_id=inst)
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    units = sum((lot.remaining_units for lot in rep.open_lots if lot.instrument_id == inst), D(0))
    assert units == D("20")
    gains = realized_gains(ledger, FY, PAN)
    # Three kept sales of 40 units, each at cost 10 and sale 12: total gain ₹240 (a linked queue
    # may show one sale split across accounts, so check the totals and per-unit gain).
    assert sum((r.units for r in gains.rows), D(0)) == D("120")
    assert sum((r.gain for r in gains.rows), D(0)) == D("240.00")
    assert all(r.gain == r.units * 2 for r in gains.rows)
    conn.close()


def test_nsdl_and_cdsl_different_dates_with_unexplained_units_cannot_compare(tmp_path: Path):
    tb = {
        "raw": zerodha_file([("HDFCBANK", "INE040A01034", "2025-05-20", "buy", "30", "100.00", "T1")]),
        "name": "tb.csv",
    }
    cdsl = _dem_cas("2025-06-10", "11111111", 30, file_type=FileType.CDSL)
    nsdl = _dem_cas("2025-06-20", "22222222", 10, file_type=FileType.NSDL, dp="IN300001")
    for idx, order in enumerate([(0, 1, 2), (2, 1, 0)]):
        cfg, conn = setup(tmp_path / f"b1{idx}")
        for j in order:
            _app_import(conn, cfg, [tb, cdsl, nsdl][j])
        rows = [r for r in compute_reconcile(load_ledger(conn)) if r.isin == "INE040A01034"]
        assert rows and all(r.status == "can't compare" for r in rows), rows
        conn.close()
    # When both statements are explained by purchases on record, distinct dates still match.
    from tests.ledger.test_unknown_date_order import Book

    b = Book()
    a_acc = b.account("D001", kind="demat", institution="CDSL")
    n_acc = b.account("IN30000122222222", kind="demat", institution="NSDL")
    inst = b.instrument(name="HDFC Bank Ltd")
    b.event("BUY", "2025-05-20", "30", "3000", acc=a_acc, inst=inst, price="100")
    b.event("BUY", "2025-06-15", "10", "1000", acc=n_acc, inst=inst, price="100")
    b.snapshot(a_acc, inst, "2025-06-10", "30")
    b.snapshot(n_acc, inst, "2025-06-20", "10")
    from dataclasses import replace as dc_replace

    ledger = b.ledger()
    ledger.snapshots = [
        dc_replace(
            snap,
            source_kind="cas_cdsl" if snap.account_id == a_acc else "cas_nsdl",
        )
        for snap in ledger.snapshots
    ]
    rows = compute_reconcile(ledger)
    assert rows and all(r.status == "match" for r in rows), rows


def test_one_side_move_and_statement_day_move_are_cannot_compare() -> None:
    from tests.ledger.test_unknown_date_order import Book

    # (a) Only B's incoming move of 10 on 15 Jun is on record; A's earlier statement still shows 30.
    b = Book()
    a_acc = b.account("11111111", kind="demat", institution="CDSL")
    n_acc = b.account("IN30000122222222", kind="demat", institution="NSDL")
    inst = b.instrument(name="HDFC Bank Ltd")
    b.event("BUY", "2025-05-20", "30", "3000", acc=a_acc, inst=inst, price="100")
    b.event(
        "TRANSFER_IN", "2025-06-15", "10", "0", acc=n_acc, inst=inst,
        detail={"cdsl_depository_txn": True, "narration": "Off Market Transfer"},
    )
    b.snapshot(a_acc, inst, "2025-06-10", "30")
    b.snapshot(n_acc, inst, "2025-06-20", "10")
    rows = compute_reconcile(b.ledger())
    assert rows and all(r.status == "can't compare" for r in rows), rows

    # (b) 30 bought in A and 10 moved A -> B on 20 Jun, the day of B's statement; both sides on record.
    b = Book()
    a_acc = b.account("11111111", kind="demat", institution="CDSL")
    n_acc = b.account("IN30000122222222", kind="demat", institution="NSDL")
    inst = b.instrument(name="HDFC Bank Ltd")
    b.event("BUY", "2025-05-20", "30", "3000", acc=a_acc, inst=inst, price="100")
    move = {"cdsl_depository_txn": True, "narration": "Off Market Transfer"}
    b.event("TRANSFER_OUT", "2025-06-20", "10", "0", acc=a_acc, inst=inst, detail=move)
    b.event("TRANSFER_IN", "2025-06-20", "10", "0", acc=n_acc, inst=inst, detail=move)
    b.snapshot(a_acc, inst, "2025-06-10", "30")
    b.snapshot(n_acc, inst, "2025-06-20", "10")
    rows = compute_reconcile(b.ledger())
    assert rows and all(r.status == "can't compare" for r in rows), rows

    # When the later statement's 10 units are a purchase on record, both statements match.
    b = Book()
    a_acc = b.account("11111111", kind="demat", institution="CDSL")
    n_acc = b.account("IN30000122222222", kind="demat", institution="NSDL")
    inst = b.instrument(name="HDFC Bank Ltd")
    b.event("BUY", "2025-05-20", "30", "3000", acc=a_acc, inst=inst, price="100")
    b.event("BUY", "2025-06-15", "10", "1000", acc=n_acc, inst=inst, price="100")
    b.snapshot(a_acc, inst, "2025-06-10", "30")
    b.snapshot(n_acc, inst, "2025-06-20", "10")
    rows = compute_reconcile(b.ledger())
    assert rows and all(r.status == "match" for r in rows), rows


def test_same_day_key_time_ids_and_file_rows(tmp_path: Path):
    from dataclasses import replace as dc_replace

    from tests.ledger.test_unknown_date_order import Book

    # B3: own account first even when the other file has an unrelated row above its purchase.
    b = Book()
    d = b.account("D001", kind="demat", institution="CDSL")
    one = b.account("Z001", kind="broker", institution="Zerodha")
    two = b.account("Z002", kind="broker", institution="Groww")
    inst = b.instrument()
    b.event("BUY", "2025-02-05", "10", "1000", acc=one, inst=inst, price="100")
    b.event("BUY", "2025-02-05", "10", "2000", acc=two, inst=inst, price="200")
    b.events = [
        dc_replace(ev, import_file_id=1, detail={**(ev.detail or {}), "_row_index": 0})
        if ev.account_id == one
        else dc_replace(ev, import_file_id=2, detail={**(ev.detail or {}), "_row_index": 1})
        for ev in b.events
    ]
    b.event("SELL", "2025-05-10", "10", "3000", acc=two, inst=inst, price="300")
    ledger = b.ledger()
    ledger.account_links = {one: d, two: d}
    (row,) = realized_gains(ledger, FY, "QQQQQ1111Q", replay=replay_lots(ledger)).rows
    assert (row.actual_cost, row.gain) == (D("2000.00"), D("1000.00"))

    # B4: 9:30 comes before 14:00 and 09:30 AM before 02:00 PM (real times, not text).
    for t1, t2 in (("9:30:00", "14:00:00"), ("09:30:00 AM", "02:00:00 PM")):
        b2 = Book()
        acc = b2.account("D001", kind="demat", institution="CDSL")
        i2 = b2.instrument()
        b2.event("BUY", "2025-02-05", "10", "1000", acc=acc, inst=i2, price="100", detail={"order_execution_time": t1})
        b2.event("BUY", "2025-02-05", "10", "2000", acc=acc, inst=i2, price="200", detail={"order_execution_time": t2})
        b2.event("SELL", "2025-05-10", "10", "3000", acc=acc, inst=i2, price="300")
        (row2,) = realized_gains(b2.ledger(), FY, "QQQQQ1111Q").rows
        assert (row2.actual_cost, row2.gain) == (D("1000.00"), D("2000.00"))

    # B5: same order id, trade ids 1 and 2 decide, not import order/row.
    outcomes = []
    for reverse_add in (False, True):
        b3 = Book()
        acc = b3.account("D001", kind="demat", institution="CDSL")
        i3 = b3.instrument()
        specs = [
            ("2025-02-05", "10", "1000", "100", "T1", "1"),
            ("2025-02-05", "10", "2000", "200", "T2", "1"),
        ]
        if reverse_add:
            specs.reverse()
        for day, qty, amt, px, tid, oid in specs:
            b3.event(
                "BUY", day, qty, amt, acc=acc, inst=i3, price=px,
                detail={"order_id": oid, "trade_id": tid, "order_execution_time": "2025-02-05T10:00:00"},
            )
        b3.event("SELL", "2025-05-10", "10", "3000", acc=acc, inst=i3, price="300")
        (row3,) = realized_gains(b3.ledger(), FY, "QQQQQ1111Q").rows
        outcomes.append((row3.actual_cost, row3.gain))
    assert outcomes[0] == outcomes[1] == (D("1000.00"), D("2000.00"))


def test_hand_entered_same_day_costs_filled_later_are_order_independent(tmp_path: Path):
    outcomes = []
    for idx, (first_cost, second_cost) in enumerate([("1000", "2000"), ("2000", "1000")]):
        w = World(tmp_path / f"b6_{idx}")
        try:
            inst = w.instrument("mutual_fund", "Fund One", SUMMARY_ISIN)
            row1 = w.event(
                w.acc_a, inst, "TRANSFER_IN", "2025-02-05", "10", "0",
                detail={"cost_known": False, "acquired_known": False},
            )
            row2 = w.event(
                w.acc_a, inst, "TRANSFER_IN", "2025-02-05", "10", "0",
                detail={"cost_known": False, "acquired_known": False},
            )
            edit_event(w.conn, row1, amount=first_cost, price=str(D(first_cost) / 10), cost_known=True, acquired_on="2020-01-01")
            edit_event(w.conn, row2, amount=second_cost, price=str(D(second_cost) / 10), cost_known=True, acquired_on="2020-01-01")
            w.sell(w.acc_a, inst, "2025-06-01", "10", "3000")
            w.sell(w.acc_a, inst, "2025-07-01", "10", "3000")
            gains = realized_gains(load_ledger(w.conn), FY, PAN_A)
            outcomes.append(sorted((r.sell_date, r.actual_cost, r.gain) for r in gains.rows))
        finally:
            w.conn.close()
    assert outcomes[0] == outcomes[1]
    assert sorted((r[1], r[2]) for r in outcomes[0]) == [
        (D("1000.00"), D("2000.00")),
        (D("2000.00"), D("1000.00")),
    ]


def test_a_ledger_whose_skipped_rows_cannot_be_read_does_not_load(tmp_path: Path):
    _cfg, conn = setup(tmp_path)
    conn.execute("ALTER TABLE skipped_conflicts RENAME TO unreadable_conflicts")
    with pytest.raises(sqlite3.OperationalError):
        load_ledger(conn)
    conn.close()
