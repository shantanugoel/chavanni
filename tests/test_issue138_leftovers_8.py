"""Issue #138 batch 8: broker to fund folio links, fund overlap, same-day dates and fixed order.

All PANs, names and statements are made up. Expected figures are worked out by hand.
"""

from __future__ import annotations

import contextlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import FileType, TransactionType

from ca_world import PAN_A, World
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
from fix122c_helpers import (
    PAN,
    SUMMARY_ISIN,
    chavanni_file,
    setup,
    summary_cas_model,
    zerodha_file,
)
from test_fix122d import _detailed_cas, cas_spec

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
    assert not ledger.proven_folio_links
    broker = next(
        a.id for a in ledger.accounts.values() if a.institution == "Zerodha"
    )
    assert ledger.proven_folio_links.get(broker, ()) == ()
    units, _cost, unmatched, _rep = _fund_summary(conn)
    assert units == D("200")
    assert [u.units for u in unmatched] == [D("30")]
    health = build_data_health(ledger, conn, cfg, pan=PAN, today=date(2026, 12, 18))
    item = next(i for i in health["items"] if i["code"] == "folio_link_unverified")
    assert "2025-05-10" in (item["detail"] or "")
    assert "PPFAS" in (item["detail"] or "")
    assert "Zerodha" in (item["detail"] or "")
    assert f"account={broker}" in (item["link_path"] or "")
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
    assert _fund_summary(conn)[0] == D("70")

    reverse_import(conn, trade_res.import_file_id)
    assert _fund_summary(conn)[0] == D("100")
    _app_import(conn, cfg, trade)
    assert _fund_summary(conn)[0] == D("70")

    # Archive keeps the proven link and the same figures.
    archive = export_ledger_archive(conn)
    cfg2, conn2 = setup(tmp_path / "archive")
    prev = preview_import(conn2, archive, "ledger.zip")
    commit_import(conn2, cfg2, prev, archive)
    ledger2 = load_ledger(conn2)
    assert ledger2.proven_folio_links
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
        set_account_link(w.conn, broker, folio)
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
            set_account_link(w.conn, broker, folio)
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
            assert "may be counted twice" in rows[0].note
            assert "PPFAS" in rows[0].note and "Zerodha" in rows[0].note
            h = next(h for h in compute_holdings(ledger, rep, pan=PAN_A) if h.isin == SUMMARY_ISIN)
            q = holding_quality(ledger, h, replay=rep)
            assert POSSIBLE_DOUBLE_COUNT in q.codes
            reason = next(r for r in q.reasons if r.code == POSSIBLE_DOUBLE_COUNT)
            assert "may be counted twice" in (reason.detail or "")
            assert "Zerodha" in (reason.detail or "")
            assert h.quality_note and "may be counted twice" in h.quality_note
    finally:
        w.conn.close()


# --------------------------------------------------------------------------------------
# Point 3: statements of two demats on different dates
# --------------------------------------------------------------------------------------


def _dem_cas(day: str, client: str, qty: int, *, file_type=FileType.CDSL) -> dict:
    from fix122c_helpers import demat_cas_model

    return cas_spec(
        f"cas-{day}-{client}",
        demat_cas_model(
            day,
            [
                {
                    "client_id": client,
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
        (buys("10.00", "20.00"), "1000"),
        (buys("20.00", "10.00"), "2000"),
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
    assert not ledger.proven_folio_links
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
        # Without the old row's order key ₹2,000 would come first now; it keeps its place first.
        assert (row.actual_cost, row.gain) == (D("3000.00"), D("0.00"))
    finally:
        w.conn.close()
