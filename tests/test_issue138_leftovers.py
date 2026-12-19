"""Leftovers from #138: statement matching, Data Health, tax notes and bonus rows.

All PANs, names and statements here are made up.
"""

from __future__ import annotations

import contextlib
import json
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
from fastapi.testclient import TestClient

import test_data_health as dh
from ca_world import PAN_A, World
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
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
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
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
def _tradebook(rows: list[tuple[str, str, str, str, str, str]]) -> dict:
    return {"raw": zerodha_file(rows), "name": "tradebook.csv"}


def _detailed_purchase(
    transactions: list[tuple[str, int, int]], *, close: int, statement: str = "2025-04-30"
) -> dict:
    return cas_spec(
        "detailed",
        _detailed_cas(
            statement,
            "12345678/90",
            [
                (day, TransactionType.PURCHASE, qty, amount, amount // qty if qty else 0)
                for day, qty, amount in transactions
            ],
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
    return units, cost, rep.unmatched_disposals, rep.open_lots


def _assert_tradebook_kept(conn) -> None:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    lots = [
        lot
        for lot in rep.open_lots
        if ledger.instruments[lot.instrument_id].isin == SUMMARY_ISIN
    ]
    assert lots
    assert all(ledger.accounts[lot.account_id].kind != "mf_folio" for lot in lots)


def test_detailed_cas_then_tradebook_sale_is_applied_in_both_orders(tmp_path: Path) -> None:
    specs = [
        _tradebook(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
            ]
        ),
        _detailed_purchase([("2025-02-05", 100, 1000)], close=100),
    ]
    for idx, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / f"order{idx}")
        for j in order:
            _app_import(conn, cfg, specs[j])
        assert _fund_summary(conn)[0] == D("70"), order
        assert _fund_summary(conn)[1] == D("700"), order
        assert not _fund_summary(conn)[2], order
        gains = realized_gains(load_ledger(conn), "2025-26", PAN)
        assert sum((r.units for r in gains.rows), D(0)) == D("30"), order
        assert sum((r.gain for r in gains.rows), D("0.00")) == D("60.00"), order
        if order == (1, 0):  # CAS first: the tradebook row replaces the CAS row
            _assert_tradebook_kept(conn)
        conn.close()


def test_yearly_tradebooks_in_separate_files_match_tradebook_first(tmp_path: Path) -> None:
    cas = _detailed_purchase([("2025-02-05", 100, 1000)], close=100)
    buy = _tradebook([("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1")])
    sale = _tradebook([("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2")])
    for idx, specs in enumerate(([cas, buy, sale], [buy, sale, cas], [buy, cas, sale])):
        cfg, conn = setup(tmp_path / f"yearly{idx}")
        for spec in specs:
            _app_import(conn, cfg, spec)
        assert _fund_summary(conn)[0] == D("70"), specs
        assert not _fund_summary(conn)[2]
        gains = realized_gains(load_ledger(conn), "2025-26", PAN)
        assert sum((r.gain for r in gains.rows), D("0.00")) == D("60.00")
        conn.close()


def test_two_brokers_with_the_same_purchase_and_sales_match_tradebook_first(tmp_path: Path) -> None:
    cas = _detailed_purchase([("2025-02-05", 100, 1000)], close=100)
    broker_one = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
        ]
    )
    broker_two = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-01-05", "buy", "40", "10.00", "B1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-12", "sell", "40", "12.00", "B2"),
        ]
    )
    for idx, specs in enumerate(
        ([cas, broker_one, broker_two], [broker_one, broker_two, cas], [broker_two, broker_one, cas])
    ):
        cfg, conn = setup(tmp_path / f"brokers{idx}")
        for spec in specs:
            _app_import(conn, cfg, spec)
        assert _fund_summary(conn)[0] == D("70"), specs
        assert not _fund_summary(conn)[2]
        gains = realized_gains(load_ledger(conn), "2025-26", PAN)
        assert sum((r.gain for r in gains.rows), D("0.00")) == D("140.00"), specs
        conn.close()


def test_sale_uses_the_broker_purchase_fifo_and_original_date(tmp_path: Path) -> None:
    # February lot first; a later May lot must not be sold before it.
    cas = _detailed_purchase([("2025-02-05", 100, 1000)], close=100)
    trade = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-01", "buy", "20", "11.00", "T2"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T3"),
        ]
    )
    cfg, conn = setup(tmp_path / "fifo")
    _app_import(conn, cfg, cas)
    _app_import(conn, cfg, trade)
    assert _fund_summary(conn)[0] == D("90")
    assert _fund_summary(conn)[1] == D("920")
    gains = realized_gains(load_ledger(conn), "2025-26", PAN)
    assert sum((r.gain for r in gains.rows), D("0.00")) == D("60.00")
    conn.close()

    # The sale keeps the old purchase date and long-term term, not the May purchase date.
    cas2 = _detailed_purchase(
        [("2024-02-05", 100, 1000)], close=100, statement="2025-04-30"
    )
    trade2 = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2024-02-05", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-12", "buy", "30", "11.00", "T2"),
            ("PPFAS", SUMMARY_ISIN, "2025-06-10", "sell", "30", "12.00", "T3"),
        ]
    )
    cfg2, conn2 = setup(tmp_path / "date")
    _app_import(conn2, cfg2, cas2)
    _app_import(conn2, cfg2, trade2)
    gains2 = realized_gains(load_ledger(conn2), "2025-26", PAN)
    (row,) = gains2.rows
    assert row.acq_date == date(2024, 2, 5)
    assert row.gain == D("60.00")
    conn2.close()


def test_sale_of_120_uses_older_broker_lots_in_fifo(tmp_path: Path) -> None:
    cas = _detailed_purchase(
        [("2023-02-06", 100, 1000)], close=100, statement="2025-04-30"
    )
    trade = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2023-02-06", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-02", "buy", "50", "20.00", "T2"),
            ("PPFAS", SUMMARY_ISIN, "2025-08-11", "sell", "120", "15.00", "T3"),
        ]
    )
    for idx, order in enumerate(((0, 1), (1, 0))):
        cfg, conn = setup(tmp_path / f"fifo120_{idx}")
        for j in order:
            _app_import(conn, cfg, [cas, trade][j])
        ledger = load_ledger(conn)
        gains = realized_gains(ledger, "2025-26", PAN)
        old = next(r for r in gains.rows if r.acq_date == date(2023, 2, 6))
        new = next(r for r in gains.rows if r.acq_date == date(2025, 5, 2))
        assert (old.units, old.gain) == (D("100"), D("500.00")), order
        assert (new.units, new.gain) == (D("20"), D("-100.00")), order
        assert _fund_summary(conn)[0] == D("30")
        assert _fund_summary(conn)[1] == D("600")
        conn.close()


def test_equal_purchases_on_one_day_count_the_tradebook_copies(tmp_path: Path) -> None:
    cas_two = cas_spec(
        "detailed-two",
        _detailed_cas(
            "2025-04-30",
            "12345678/90",
            [
                ("2025-02-05", TransactionType.PURCHASE, 100, 1000, 10),
                ("2025-02-05", TransactionType.PURCHASE, 100, 1000, 10),
            ],
            close=200,
            nav=20,
            cost=2000,
        ),
    )
    two_buys = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T2"),
        ]
    )
    cas_one = _detailed_purchase([("2025-02-05", 100, 1000)], close=100)
    one_buy = _tradebook([("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1")])
    for label, specs, expected in (
        ("two-two", [cas_two, two_buys], D("200")),
        ("two-two-reverse", [two_buys, cas_two], D("200")),
        ("one-two", [cas_one, two_buys], D("200")),
        ("one-two-reverse", [two_buys, cas_one], D("200")),
    ):
        cfg, conn = setup(tmp_path / label)
        for spec in specs:
            _app_import(conn, cfg, spec)
        assert _fund_summary(conn)[0] == expected, label
        assert not _fund_summary(conn)[2], label
        conn.close()
    # One tradebook purchase against two equal CAS purchases is also the same in both orders.
    cfg, conn = setup(tmp_path / "two-one-cas")
    _app_import(conn, cfg, cas_two)
    _app_import(conn, cfg, one_buy)
    assert _fund_summary(conn)[0] == D("200")
    conn.close()


def test_part_of_the_purchases_in_the_tradebook_keeps_the_other_cas_lot(tmp_path: Path) -> None:
    cas = _detailed_purchase(
        [("2025-02-05", 100, 1000), ("2025-03-01", 50, 500)], close=150
    )
    trade = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
        ]
    )
    for idx, order in enumerate(((0, 1), (1, 0))):
        cfg, conn = setup(tmp_path / f"part{idx}")
        for j in order:
            _app_import(conn, cfg, [cas, trade][j])
        assert _fund_summary(conn)[0] == D("120"), order
        assert _fund_summary(conn)[1] == D("1200"), order
        gains = realized_gains(load_ledger(conn), "2025-26", PAN)
        assert sum((r.gain for r in gains.rows), D("0.00")) == D("60.00")
        conn.close()


def test_undo_and_reimport_either_detail_cas_or_tradebook(tmp_path: Path) -> None:
    cas = _detailed_purchase([("2025-02-05", 100, 1000)], close=100)
    trade = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
        ]
    )
    cfg, conn = setup(tmp_path)
    _, cas_res = _app_import(conn, cfg, cas)
    _, trade_res = _app_import(conn, cfg, trade)
    assert _fund_summary(conn)[0] == D("70")

    # Undoing the tradebook brings the CAS copy back.
    reverse_import(conn, trade_res.import_file_id)
    assert _fund_summary(conn)[0] == D("100")
    assert not _fund_summary(conn)[2]
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    (lot,) = [x for x in rep.open_lots if ledger.instruments[x.instrument_id].isin == SUMMARY_ISIN]
    assert ledger.accounts[lot.account_id].kind == "mf_folio"

    # Importing the tradebook again replaces it again.
    _app_import(conn, cfg, trade)
    assert _fund_summary(conn)[0] == D("70")
    _assert_tradebook_kept(conn)

    # Undoing the CAS leaves the tradebook purchase and sale in place.
    reverse_import(conn, cas_res.import_file_id)
    assert _fund_summary(conn)[0] == D("70")
    assert not _fund_summary(conn)[2]
    _assert_tradebook_kept(conn)

    # Importing the CAS again skips its copy beside the broker's purchase.
    _app_import(conn, cfg, cas)
    assert _fund_summary(conn)[0] == D("70")
    conn.close()


def test_explicit_skip_of_the_tradebook_conflict_is_respected(tmp_path: Path) -> None:
    cas = _detailed_purchase([("2025-02-05", 100, 1000)], close=100)
    trade = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
        ]
    )
    cfg, conn = setup(tmp_path)
    _app_import(conn, cfg, cas)
    raw = trade["raw"]
    asked = preview_import(conn, raw, "tradebook.csv").unconfirmed_accounts
    pans = {u.account_key: PAN for u in asked}
    prev = preview_import(conn, raw, "tradebook.csv", pan_confirmations=pans)
    (conflict,) = [d for d in prev.diff_events if d.status == "conflict"]
    assert conflict.default_resolution == "replace_existing"
    commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations=pans,
        conflict_resolutions={conflict.row_index: "skip"},
    )
    assert _fund_summary(conn)[0] == D("100")
    assert [u.units for u in _fund_summary(conn)[2]] == [D("30")]
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    (lot,) = [x for x in rep.open_lots if ledger.instruments[x.instrument_id].isin == SUMMARY_ISIN]
    assert ledger.accounts[lot.account_id].kind == "mf_folio"
    conn.close()


def test_default_replace_in_api_cli_and_inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cas = _detailed_purchase([("2025-02-05", 100, 1000)], close=100)
    trade = _tradebook(
        [
            ("PPFAS", SUMMARY_ISIN, "2025-02-05", "buy", "100", "10.00", "T1"),
            ("PPFAS", SUMMARY_ISIN, "2025-05-10", "sell", "30", "12.00", "T2"),
        ]
    )
    # API: preview exposes default_resolution and commits it without conflict_resolutions.
    cfg, conn = setup(tmp_path / "api")
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas["cas"]
    ):
        prev_cas = preview_import(conn, cas["raw"], "cas.pdf")
        commit_import(conn, cfg, prev_cas, cas["raw"], pan_confirmations={prev_cas.accounts[0].account_key: PAN})
    sess = create_session(conn, scope="full")
    with TestClient(create_app(cfg), base_url="https://localhost") as client:
        client.cookies.set(session_cookie_name(cfg), sess.session_id)
        headers = {"Origin": "https://localhost"}
        first = client.post(
            "/api/imports/preview",
            files={"file": ("tradebook.csv", trade["raw"], "text/csv")},
            headers=headers,
        ).json()
        assert first["unconfirmed_accounts"]
        key = first["unconfirmed_accounts"][0]["account_key"]
        prev = client.post(
            "/api/imports/preview",
            files={"file": ("tradebook.csv", trade["raw"], "text/csv")},
            data={"pan_confirmations": json.dumps({key: PAN})},
            headers=headers,
        ).json()
        (conflict,) = [d for d in prev["diff_events"] if d["status"] == "conflict"]
        assert conflict["default_resolution"] == "replace_existing"
        committed = client.post(
            "/api/imports/commit",
            json={
                "preview_token": prev["preview_token"],
                "pan_confirmations": {key: PAN},
            },
            headers=headers,
        )
        assert committed.status_code == 200, committed.text
        assert _fund_summary(conn)[0] == D("70")
    conn.close()

    # CLI: --commit uses the same default.
    cfg2, conn2 = setup(tmp_path / "cli")
    _app_import(conn2, cfg2, cas)
    conn2.close()
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg2.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg2.config_dir))
    from chavanni.cli.main import main as cli_main

    csv_path = tmp_path / "cli_tradebook.csv"
    csv_path.write_bytes(trade["raw"])
    cli_main(["import", str(csv_path), "--pan", PAN, "--commit"])
    conn3 = __import__("chavanni.core.db.connect", fromlist=["connect_rw"]).connect_rw(cfg2.db_path)
    assert _fund_summary(conn3)[0] == D("70")
    conn3.close()

    # Inbox pre-selects the preview's default resolution, not always skip.
    inbox = Path("frontend/src/pages/InboxPage.tsx").read_text(encoding="utf-8")
    assert 'd.default_resolution || "skip"' in inbox


# 2. A statement balance does not squeeze out units held in another account; Reconcile warns.
def test_held_fund_statement_keeps_all_units_and_reconcile_warns_possible_overlap(
    tmp_path: Path,
) -> None:
    specs = [
        _tradebook([("PPFAS", SUMMARY_ISIN, "2021-01-10", "buy", "100", "10.00", "T1")]),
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
        assert _fund_summary(conn)[0] == D("257.6"), order
        rows = [r for r in compute_reconcile(load_ledger(conn)) if r.isin == SUMMARY_ISIN]
        folio = next(r for r in rows if "12345678/90" in r.account_label)
        assert folio.status == "can't compare", (order, folio)
        assert "Zerodha" in folio.note and "100 units" in folio.note, folio.note
        assert "may be the same ones" in folio.note, folio.note
        conn.close()


def test_folio_units_are_not_reduced_for_broker_or_other_folio_holdings(tmp_path: Path) -> None:
    # Broker 100 + statement folio 58: main keeps 158, and Reconcile warns the units may overlap.
    specs = [
        _tradebook([("PPFAS", SUMMARY_ISIN, "2021-01-10", "buy", "100", "10.00", "T1")]),
        cas_spec(
            "summary58",
            summary_cas_model(
                "2025-06-16", [{"folio": "12345678/90", "schemes": [{"close": 58, "cost": 580}]}]
            ),
        ),
    ]
    for idx, order in enumerate([(0, 1), (1, 0)]):
        cfg, conn = setup(tmp_path / f"small{idx}")
        for j in order:
            _app_import(conn, cfg, specs[j])
        assert _fund_summary(conn)[0] == D("158"), order
        folio = next(
            r
            for r in compute_reconcile(load_ledger(conn))
            if r.isin == SUMMARY_ISIN and "12345678/90" in r.account_label
        )
        assert folio.status == "can't compare"
        assert "100 units" in folio.note
        conn.close()

    # One summary statement listing two folios 80 and 70 is kept in full beside the broker 100.
    cfg2, conn2 = setup(tmp_path / "twofolios")
    _app_import(
        conn2,
        cfg2,
        _tradebook([("PPFAS", SUMMARY_ISIN, "2021-01-10", "buy", "100", "10.00", "T1")]),
    )
    _app_import(
        conn2,
        cfg2,
        cas_spec(
            "summary-two",
            summary_cas_model(
                "2025-06-16",
                [
                    {"folio": "12345678/90", "schemes": [{"close": 80, "cost": 800}]},
                    {"folio": "12345678/91", "schemes": [{"close": 70, "cost": 700}]},
                ],
            ),
        ),
    )
    assert _fund_summary(conn2)[0] == D("250")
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


# 7. An NSDL total above the rows read warns, without making the share list incomplete.
def _nsdl_cas(
    statement_date: str,
    accounts: list[tuple[str, str, int, str]],
) -> object:
    from casparser.types import NSDLCASData

    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-04-01", "to": statement_date}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        file_type=FileType.NSDL,
        accounts=[
            DematAccount(
                name="Zerodha Broking",
                type="NSDL Demat Account",
                dp_id=dp_id,
                client_id=client_id,
                folios=1,
                balance=Decimal(balance),
                owners=[DematOwner(name="Aarav Sharma", PAN=PAN)],
                equities=(
                    [
                        Equity(
                            name="HDFC Bank Ltd",
                            isin=HDFC,
                            num_shares=Decimal(qty),
                            price=Decimal("1000"),
                            value=Decimal(qty) * Decimal("1000"),
                            symbol="HDFCBANK",
                            exchange="NSE",
                        )
                    ]
                    if qty
                    else []
                ),
                mutual_funds=[],
                bonds=[],
            )
            for dp_id, client_id, qty, balance in accounts
        ],
    )


def test_nsdl_total_above_rows_warns_and_keeps_list_complete(tmp_path: Path) -> None:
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
    assert prev.accounts[0].listing_complete is True
    assert any(
        "row or a whole section may not have been read" in w for w in prev.warnings
    ), prev.warnings
    (stored,) = conn.execute("SELECT complete FROM statement_account_lists").fetchall()
    assert stored["complete"] == 1
    conn.close()

    # Only a stated total more than ₹1 above the rows read warns.
    from chavanni.core.ingest.parsers.cas_pdf import parse_cas_pdf

    for balance, warns in (
        ("6000", False),
        ("6000.50", False),
        ("6001.00", False),
        ("6001.01", True),
    ):
        model = _nsdl_cas("2025-04-30", [("IN300123", "12345678", 6, balance)])
        with patch(
            "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
            return_value=model,
        ):
            parsed = parse_cas_pdf(b"%PDF-1.4 threshold")
        checked = [w for w in parsed.warnings if "may not have been read" in w]
        assert bool(checked) is warns, (balance, parsed.warnings)


def test_nsdl_extra_unread_section_does_not_double_moved_shares(tmp_path: Path) -> None:
    first = _nsdl_cas(
        "2025-04-30",
        [
            ("IN300123", "11111111", 100, "105000"),  # ₹5,000 in unread rows too
        ],
    )
    second = _nsdl_cas(
        "2025-05-31",
        [
            ("IN300123", "11111111", 0, "0"),
            ("IN300123", "22222222", 100, "100000"),
        ],
    )
    cfg, conn = setup(tmp_path)
    prev1, _ = import_file(conn, cfg, cas_spec("nsdl-apr", first))
    assert any("may not have been read" in w for w in prev1.warnings)
    import_file(conn, cfg, cas_spec("nsdl-may", second))
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    units = sum(
        (h.units for h in compute_holdings(ledger, rep, pan=PAN) if h.isin == HDFC), D(0)
    )
    assert units == D("100")
    rows = [r for r in compute_reconcile(ledger) if r.isin == HDFC]
    assert all(r.status == "match" for r in rows), rows
    conn.close()


# 8. Import preview does not count opening balances that add nothing as new.
def test_preview_does_not_count_already_counted_rows_as_new(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    _app_import(
        conn,
        cfg,
        _detailed_purchase(
            [("2025-02-05", 100, 1000)], close=100, statement="2025-03-31"
        ),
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
        assert any("Alpha Ltd" in note for note in notes), notes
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
        changed = edit_event(w.conn, body["id"], price="10")
        assert changed["amount"] == "1000.00", changed
        zeroed = edit_event(w.conn, changed["id"], price="0")
        assert zeroed["amount"] == "0.00", zeroed

        # A CAS bonus row stored as TRANSFER_IN gets the same derivation.
        cas_credit = w.event(
            w.acc_a,
            inst,
            "TRANSFER_IN",
            "2025-06-04",
            "50",
            "0",
            detail={"bonus_credit": True, "description": "Bonus"},
        )
        cas_body = edit_event(w.conn, cas_credit, price="12")
        assert cas_body["amount"] == "600.00", cas_body
    finally:
        w.conn.close()


@pytest.mark.parametrize(
    "narration",
    ["OFFMKT CR BONUS BROKING", "OFF MKT BONUS SEC", "IDT-CR BONUS SEC"],
)
def test_offmkt_and_idt_bonus_wordings_are_not_bonus_credits(narration: str) -> None:
    assert is_bonus_credit({"narration": narration}) is False
