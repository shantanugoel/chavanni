"""Regression tests for issues #79 and #86 (and their later comments).

All PANs, names and statements are made up.
"""

from __future__ import annotations

import itertools
import json
import random
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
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

from chavanni.core import clock
from chavanni.core.analytics.returns import twr_and_series
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_csv, parse_cdsl_dpc9
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.settlement import classify_narration, is_market_sale
from chavanni.core.seed_demo import seed_demo_data

PAN = "ABCDE1234F"
OTHER = "FGHIJ5678K"
HDFC = "INE040A01034"
INFY = "INE009A01021"
REL = "INE002A01018"
SUMMARY_ISIN = "INF879O01027"  # PPFAS Flexi Cap in seed-demo
CHAV_HEADER = (
    "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
)
ZERODHA_HEADER = (
    "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
)


def _setup(path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=path / "data", config_dir=path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _import(
    conn,
    cfg,
    raw: bytes,
    name: str,
    *,
    pan: str = PAN,
    cas_model=None,
    resolutions=None,
):
    if cas_model is not None:
        with patch(
            "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
            return_value=cas_model,
        ):
            prev = preview_import(conn, raw, name)
            confirmations = {u.account_key: pan for u in prev.unconfirmed_accounts}
            res = commit_import(
                conn,
                cfg,
                prev,
                raw,
                pan_confirmations=confirmations,
                conflict_resolutions=resolutions,
            )
    else:
        prev = preview_import(conn, raw, name)
        confirmations = {u.account_key: pan for u in prev.unconfirmed_accounts}
        res = commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations=confirmations,
            conflict_resolutions=resolutions,
        )
    return prev, res


def _holdings(conn) -> list[tuple[str, Decimal, Decimal | None, bool]]:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return sorted(
        (h.isin or "", h.units, h.cost_basis, h.cost_known)
        for h in compute_holdings(ledger, rep, pan=PAN)
    )


def _direct_account(conn, kind: str, institution: str, external_id: str, pan=PAN) -> int:
    now = clock.today_ist().isoformat()
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, "
                "holding_pattern, owner_confirmed_at, status, created_at) "
                "VALUES (?, ?, ?, ?, 'single', ?, 'active', ?)",
                (kind, institution, external_id, pan, now, now),
            ).lastrowid
        )


def _direct_instrument(conn, kind: str, isin: str, name: str) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, exchange, name) VALUES (?, ?, 'NSE', ?)",
                (kind, isin, name),
            ).lastrowid
        )


def _direct_event(
    conn,
    *,
    event_type: str,
    account_id: int,
    instrument_id: int,
    trade_date: str,
    quantity: str,
    price: str = "0",
    amount: str | None = None,
    detail: dict | None = None,
    dedup_key: str | None = None,
) -> int:
    now = clock.today_ist().isoformat()
    if amount is None:
        amount = str(Decimal(quantity) * Decimal(price))
    with write_tx(conn):
        return int(
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, source_kind,
                    import_file_id, dedup_key, occurrence_index, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '0', 'INR', 'manual', NULL, ?, 0, ?, ?)
                """,
                (
                    event_type,
                    account_id,
                    instrument_id,
                    trade_date,
                    trade_date if event_type == "OPENING_LOT" else None,
                    quantity,
                    price,
                    amount,
                    dedup_key
                    or f"test-{event_type}-{account_id}-{instrument_id}-{trade_date}-{quantity}",
                    json.dumps(detail or {}),
                    now,
                ),
            ).lastrowid
        )


def _direct_snapshot(
    conn,
    *,
    account_id: int,
    instrument_id: int,
    as_of: str,
    reported_units: str,
    source_kind: str = "cas_cams",
) -> None:
    now = clock.today_ist().isoformat()
    with write_tx(conn):
        imp = int(
            conn.execute(
                "INSERT INTO import_files (sha256, filename, parser_version, source_kind, "
                "imported_at, status, summary) VALUES (?, ?, 'test-v1', ?, ?, 'committed', '{}')",
                (f"test-{as_of}-{account_id}-{instrument_id}", "test.csv", source_kind, now),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, "
            "as_of, reported_units, source_kind) VALUES (?, ?, ?, ?, ?, ?)",
            (imp, account_id, instrument_id, as_of, reported_units, source_kind),
        )


# --------------------------------------------------------------------------------------
# #79 item 1: DPC9 narration/remarks
# --------------------------------------------------------------------------------------


def _udiff_with_one_row(drcr: str, narration: str) -> bytes:
    return (
        '"BO ID","1208160012345678"\n'
        '"PAN","ABCDE1234F"\n'
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit",'
        '"Quantity","Current Balance","Counter Party BO ID","Description"\n'
        f'"24-11-2026","S1","{REL}","RELIANCE INDUSTRIES LTD EQ","{drcr}","5.000",'
        f'"0","1208160000000000","{narration}"\n'
        '"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
        '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
        f'"{REL}","RELIANCE INDUSTRIES LTD EQ","5.000","0.000","0.000","0.000","5.000","14900.00"\n'
    ).encode()


@pytest.mark.parametrize(
    ("drcr", "narration", "kind", "market_sale"),
    [
        ("DR", "Market Sale", "market", True),
        ("CR", "Off-Market Transfer", "off_market", False),
        ("DR", "Off-Market Transfer", "off_market", False),
    ],
)
def test_dpc9_remarks_are_classified_like_the_matching_udiff_row(
    drcr: str, narration: str, kind: str, market_sale: bool
) -> None:
    dpc9 = (
        "01~1208160012345678~ABCDE1234F~30112026\n"
        f"04~TXN9001~1208160012345678~{REL}~RELIANCE INDUSTRIES LTD~{drcr}~24112026~"
        f"5.000~2950.50~{narration}\n"
    ).encode()
    parsed_dpc9 = parse_cdsl_dpc9(dpc9)
    assert len(parsed_dpc9.events) == 1
    dpc9_ev = parsed_dpc9.events[0]
    assert dpc9_ev.detail.get("narration") == narration
    assert classify_narration(dpc9_ev.detail) == kind
    assert is_market_sale(dpc9_ev.event_type, dpc9_ev.detail) is market_sale

    parsed_udiff = parse_cdsl_csv(_udiff_with_one_row(drcr, narration))
    udiff_ev = parsed_udiff.events[0]
    assert classify_narration(dpc9_ev.detail) == classify_narration(udiff_ev.detail)
    assert is_market_sale(dpc9_ev.event_type, dpc9_ev.detail) == is_market_sale(
        udiff_ev.event_type, udiff_ev.detail
    )


def test_dpc9_off_market_credit_does_not_settle_broker_trade(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _import(
        conn,
        cfg,
        ZERODHA_HEADER.encode()
        + f"RELIANCE,{REL},2026-11-20,NSE,EQ,buy,10,1000.00,B1\n".encode(),
        "tb.csv",
    )
    dpc9 = (
        "01~1208160012345678~ABCDE1234F~30112026\n"
        f"04~TXN9001~1208160012345678~{REL}~RELIANCE INDUSTRIES LTD~CR~23112026~"
        "10.000~2950.50~Off-Market Transfer\n"
        f"07~1208160012345678~{REL}~RELIANCE INDUSTRIES LTD~10.000~29505.00~30112026\n"
    ).encode()
    udiff = (
        '"BO ID","1208160012345678"\n'
        '"PAN","ABCDE1234F"\n'
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit",'
        '"Quantity","Current Balance","Counter Party BO ID","Description"\n'
        f'"23-11-2026","S1","{REL}","RELIANCE INDUSTRIES LTD EQ","CR","10.000",'
        '"10.000","1208160000000000","Off-Market Transfer"\n'
        '"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
        '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
        f'"{REL}","RELIANCE INDUSTRIES LTD EQ","10.000","0.000","0.000","0.000","10.000","29505.00"\n'
    ).encode()
    dpc9_status = preview_import(conn, dpc9, "d.dpc9").diff_events[0]
    udiff_status = preview_import(conn, udiff, "u.csv").diff_events[0]
    assert dpc9_status.status == udiff_status.status == "question"
    assert dpc9_status.question_kind == udiff_status.question_kind == "credit"
    conn.close()


def test_dpc9_real_layout_keeps_transaction_particulars() -> None:
    raw = (
        b"01~12081600~1208160012345678~ABCDE1234F~01112026~30112026\n"
        b"02~INE002A01018~RELIANCE INDUSTRIES LTD~S1~0~EQ\n"
        b"03~01112026~Opening Balance~~~100.000\n"
        b"04~24112026~Market Sale~D~5.000~95.000~S1~CS1~12345678~DIS1\n"
        b"05~30112026~Closing Balance~~~95.000\n"
        b"07~1208160012345678~INE002A01018~RELIANCE INDUSTRIES LTD~95.000~280000.00~30112026\n"
    )
    parsed = parse_cdsl_dpc9(raw)
    assert len(parsed.events) == 1
    ev = parsed.events[0]
    assert ev.quantity == Decimal("5.000")
    assert ev.event_type == "TRANSFER_OUT"
    assert ev.detail.get("narration") == "Market Sale"
    assert is_market_sale(ev.event_type, ev.detail) is True


# --------------------------------------------------------------------------------------
# #79 item 2: seed-demo Reconcile
# --------------------------------------------------------------------------------------


def test_seed_demo_has_no_reconcile_mismatch(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    seed_demo_data(conn)
    rows = compute_reconcile(load_ledger(conn))
    assert rows
    assert [r for r in rows if r.status == "mismatch"] == []
    conn.close()


# --------------------------------------------------------------------------------------
# #79 item 3: Reconcile with different statement dates
# --------------------------------------------------------------------------------------


def test_reconcile_compares_each_account_at_its_own_statement_date(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)",
            (PAN, clock.today_ist().isoformat()),
        )
    inst = _direct_instrument(conn, "equity", HDFC, "HDFC Bank Ltd")
    acc_a = _direct_account(conn, "demat", "CDSL", "1208160011111111")
    acc_b = _direct_account(conn, "demat", "CDSL", "1208160022222222")
    _direct_event(
        conn,
        event_type="BUY",
        account_id=acc_a,
        instrument_id=inst,
        trade_date="2025-01-10",
        quantity="10",
        price="100",
    )
    _direct_event(
        conn,
        event_type="SELL",
        account_id=acc_a,
        instrument_id=inst,
        trade_date="2025-02-10",
        quantity="5",
        price="110",
    )
    _direct_event(
        conn,
        event_type="BUY",
        account_id=acc_b,
        instrument_id=inst,
        trade_date="2025-02-15",
        quantity="5",
        price="120",
    )
    _direct_snapshot(
        conn,
        account_id=acc_a,
        instrument_id=inst,
        as_of="2025-01-31",
        reported_units="10",
        source_kind="cas_cdsl",
    )
    _direct_snapshot(
        conn,
        account_id=acc_b,
        instrument_id=inst,
        as_of="2025-02-28",
        reported_units="5",
        source_kind="cas_cdsl",
    )
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert len(rows) == 2
    by_account = {r.account_id: r for r in rows}
    assert by_account[acc_a].as_of == date(2025, 1, 31)
    assert by_account[acc_a].reported_units == Decimal("10")
    assert by_account[acc_a].computed_units == Decimal("10")
    assert by_account[acc_a].status == "match"
    assert by_account[acc_b].as_of == date(2025, 2, 28)
    assert by_account[acc_b].reported_units == Decimal("5")
    assert by_account[acc_b].computed_units == Decimal("5")
    assert by_account[acc_b].status == "match"
    conn.close()


def test_reconcile_mixed_dates_does_not_hide_a_mismatch(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)",
            (PAN, clock.today_ist().isoformat()),
        )
    inst = _direct_instrument(conn, "equity", HDFC, "HDFC Bank Ltd")
    acc_a = _direct_account(conn, "demat", "CDSL", "1208160011111111")
    acc_b = _direct_account(conn, "demat", "CDSL", "1208160022222222")
    _direct_event(
        conn,
        event_type="BUY",
        account_id=acc_a,
        instrument_id=inst,
        trade_date="2025-01-10",
        quantity="10",
        price="100",
    )
    _direct_event(
        conn,
        event_type="SELL",
        account_id=acc_a,
        instrument_id=inst,
        trade_date="2025-02-10",
        quantity="5",
        price="110",
    )
    _direct_event(
        conn,
        event_type="BUY",
        account_id=acc_b,
        instrument_id=inst,
        trade_date="2025-02-15",
        quantity="5",
        price="120",
    )
    _direct_snapshot(
        conn,
        account_id=acc_a,
        instrument_id=inst,
        as_of="2025-01-31",
        reported_units="10",
    )
    _direct_snapshot(
        conn,
        account_id=acc_b,
        instrument_id=inst,
        as_of="2025-02-28",
        reported_units="7",
    )
    rows = {r.account_id: r for r in compute_reconcile(load_ledger(conn), pan=PAN)}
    assert rows[acc_a].status == "match"
    assert rows[acc_b].status == "mismatch"
    assert rows[acc_b].diff_units == Decimal("-2")
    conn.close()


# --------------------------------------------------------------------------------------
# #79 comment: a group with no question must state the actual holdings change
# --------------------------------------------------------------------------------------


def test_settled_group_that_replaces_opening_balance_states_the_change(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)",
            (PAN, clock.today_ist().isoformat()),
        )
    inst = _direct_instrument(conn, "equity", INFY, "Infosys Ltd")
    acc = _direct_account(conn, "demat", "CDSL", "1208160012345678")
    _import(
        conn,
        cfg,
        ZERODHA_HEADER.encode()
        + f"INFY,{INFY},2025-02-01,NSE,EQ,buy,10,1000.00,B1\n".encode(),
        "tb.csv",
    )
    # An opening balance already in the ledger beside the broker account's trades (for example
    # from an earlier import before broker history existed) must be accounted for.
    _direct_event(
        conn,
        event_type="OPENING_LOT",
        account_id=acc,
        instrument_id=inst,
        trade_date="2025-01-01",
        quantity="10",
        detail={
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
        dedup_key="opening-1",
    )
    cdsl = (
        '"BO ID","1208160012345678"\n'
        '"PAN","ABCDE1234F"\n'
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit",'
        '"Quantity","Current Balance","Counter Party BO ID","Description"\n'
        f'"02-02-2025","S1","{INFY}","INFOSYS LTD EQ","CR","10.000",'
        '"10.000","1208160000000000","Market Purchase"\n'
        '"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
        '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
        f'"{INFY}","INFOSYS LTD EQ","10.000","0.000","0.000","0.000","10.000","10000.00"\n'
    ).encode()
    prev = preview_import(conn, cdsl, "c.csv")
    group = next(g for g in prev.depository_groups if g.isin == INFY)
    assert group.add_units == group.skip_units == Decimal("-10")
    assert not group.needs_answer
    assert "10" in group.reason and ("remov" in group.reason.lower() or "-10" in group.reason)
    row = next(d for d in prev.diff_events if d.isin == INFY)
    assert "No units are added" not in row.reason
    assert "10" in row.reason and ("remov" in row.reason.lower() or "-10" in row.reason)
    conn.close()


# --------------------------------------------------------------------------------------
# #79 comment: linking/importing an opening balance must not depend on import order
# --------------------------------------------------------------------------------------


def _demat_cas_model() -> NSDLCASData:
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "01-Mar-2026", "to": "31-Mar-2026"}),
        investor_info=InvestorInfo(
            name="Aarav Sharma",
            email="aarav@example.com",
            address="Bengaluru",
            mobile="9999999999",
        ),
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Zerodha Broking",
                type="CDSL Demat Account",
                dp_id="12081600",
                client_id="99998888",
                folios=1,
                balance=Decimal("17800"),
                owners=[DematOwner(name="Aarav Sharma", PAN=PAN)],
                equities=[
                    Equity(
                        name="HDFC Bank Ltd",
                        isin=HDFC,
                        num_shares=Decimal("10"),
                        price=Decimal("1780"),
                        value=Decimal("17800"),
                        symbol="HDFCBANK",
                        exchange="NSE",
                    )
                ],
                mutual_funds=[],
                bonds=[],
            )
        ],
    )


def test_demat_opening_balance_and_broker_trades_agree_in_either_order(tmp_path: Path) -> None:
    cas_raw = b"%PDF-1.4 made-up demat cas"
    broker_raw = (
        ZERODHA_HEADER.encode()
        + f"HDFCBANK,{HDFC},2026-01-10,NSE,EQ,buy,10,1650.00,Z1\n".encode()
    )
    outcomes = []
    for idx, order in enumerate(
        [("cas", "broker"), ("broker", "cas")],
    ):
        cfg, conn = _setup(tmp_path / f"order_{idx}")
        for kind in order:
            if kind == "cas":
                _import(conn, cfg, cas_raw, "demat.pdf", cas_model=_demat_cas_model())
            else:
                _import(conn, cfg, broker_raw, "z.csv", pan=PAN)
        ledger = load_ledger(conn)
        holdings = _holdings(conn)
        rec = sorted(
            (r.isin, r.as_of.isoformat(), r.status, r.reported_units, r.computed_units)
            for r in compute_reconcile(ledger, pan=PAN)
        )
        outcomes.append((holdings, rec))
        conn.close()
    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0] == [(HDFC, Decimal("10"), Decimal("16500.00"), True)]
    assert all(row[2] == "match" for row in outcomes[0][1])


def test_undo_restores_opening_balance_after_broker_trade_in_either_order(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    cas_raw = b"%PDF-1.4 made-up demat cas"
    broker_raw = (
        ZERODHA_HEADER.encode()
        + f"HDFCBANK,{HDFC},2026-01-10,NSE,EQ,buy,10,1650.00,Z1\n".encode()
    )
    _import(conn, cfg, cas_raw, "demat.pdf", cas_model=_demat_cas_model())
    _, res = _import(conn, cfg, broker_raw, "z.csv", pan=PAN)
    assert _holdings(conn) == [(HDFC, Decimal("10"), Decimal("16500.00"), True)]
    reverse_import(conn, res.import_file_id)
    assert _holdings(conn) == [(HDFC, Decimal("10"), None, False)]
    assert all(r.status == "match" for r in compute_reconcile(load_ledger(conn), pan=PAN))
    conn.close()


# --------------------------------------------------------------------------------------
# #86: a second mutual-fund folio is a separate holding
# --------------------------------------------------------------------------------------


def _summary_cas_model(folio: str = "12345678/90") -> CASData:
    return CASData(
        statement_period=StatementPeriod(**{"from": "01-Apr-2025", "to": "31-Mar-2026"}),
        investor_info=InvestorInfo(
            name="Aarav Sharma",
            email="aarav@example.com",
            address="Bengaluru",
            mobile="9999999999",
        ),
        cas_type=CASFileType.SUMMARY,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio=folio,
                amc="PPFAS Mutual Fund",
                name="Aarav Sharma",
                schemes=[
                    Scheme(
                        scheme="Parag Parikh Flexi Cap Fund - Direct Plan - Growth",
                        rta_code="PP001",
                        rta="CAMS",
                        isin=SUMMARY_ISIN,
                        amfi="122639",
                        open=Decimal("0"),
                        close=Decimal("100"),
                        close_calculated=Decimal("100"),
                        valuation=SchemeValuation(
                            date="31-Mar-2026",
                            nav=Decimal("88"),
                            cost=Decimal("8000"),
                            value=Decimal("8800"),
                        ),
                        transactions=[],
                    )
                ],
            )
        ],
    )


def test_summary_cas_for_a_second_folio_is_imported_first_and_after_undo(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    # First folio holds the same scheme (no demo data: demo imports cannot be undone by design).
    first_raw = b"%PDF-1.4 made-up first folio summary"
    _import(
        conn,
        cfg,
        first_raw,
        "first_summary.pdf",
        cas_model=_summary_cas_model(folio="10293847/01"),
    )
    raw = b"%PDF-1.4 made-up second folio summary"
    model = _summary_cas_model(folio="12345678/90")

    def preview_and_commit():
        with patch(
            "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
            return_value=model,
        ):
            prev = preview_import(conn, raw, "summary.pdf")
            confirmations = {u.account_key: PAN for u in prev.unconfirmed_accounts}
            res = commit_import(conn, cfg, prev, raw, pan_confirmations=confirmations)
            return prev, res, confirmations

    before_holdings = _holdings(conn)
    before = {isin: units for isin, units, _cost, _known in before_holdings}
    prev1, res1, conf1 = preview_and_commit()
    assert (prev1.new_count, prev1.duplicate_count) == (1, 0)
    assert res1.inserted_events == 1
    after_first = _holdings(conn)
    by_isin = {isin: units for isin, units, _cost, _known in after_first}
    assert by_isin[SUMMARY_ISIN] == before[SUMMARY_ISIN] + Decimal("100")
    folios = conn.execute(
        "SELECT external_id FROM accounts WHERE kind = 'mf_folio' ORDER BY external_id"
    ).fetchall()
    assert [r[0] for r in folios] == ["10293847/01", "12345678/90"]
    rec1 = [
        r
        for r in compute_reconcile(load_ledger(conn), pan=PAN)
        if r.instrument_name.startswith("Parag Parikh Flexi Cap")
    ]
    assert len(rec1) == 2 and all(r.status == "match" for r in rec1)

    reverse_import(conn, res1.import_file_id)
    assert _holdings(conn) == before_holdings

    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
        return_value=model,
    ):
        prev2 = preview_import(conn, raw, "summary.pdf")
        confirmations2 = {u.account_key: PAN for u in prev2.unconfirmed_accounts} or conf1
        assert (prev2.new_count, prev2.duplicate_count) == (1, 0)
        res2 = commit_import(conn, cfg, prev2, raw, pan_confirmations=confirmations2)
    assert res2.inserted_events == 1
    assert _holdings(conn) == after_first
    rec2 = [
        r
        for r in compute_reconcile(load_ledger(conn), pan=PAN)
        if r.instrument_name.startswith("Parag Parikh Flexi Cap")
    ]
    assert len(rec2) == 2 and all(r.status == "match" for r in rec2)
    conn.close()


# --------------------------------------------------------------------------------------
# #79 (#110 follow-up): import order must not change holdings or Wealth Growth
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(4))
def test_importing_the_same_files_in_every_order_gives_the_same_holdings_and_wealth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    monkeypatch.setattr(
        clock, "now_utc", lambda: datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    )
    rng = random.Random(62000 + seed)
    qty_a, px_a = rng.randint(2, 9), rng.randint(80, 140)
    qty_b, px_b = rng.randint(3, 12), rng.randint(160, 240)
    day = f"2025-04-{rng.randint(10, 20)}"
    files = {
        "a": (
            CHAV_HEADER
            + f"TESTBROKER-A,{PAN},equity,{HDFC},HDFCBANK,HDFC Bank Ltd,BUY,{day},"
            f"{qty_a},{px_a},{qty_a * px_a},0\n"
        ).encode(),
        "b": (
            CHAV_HEADER
            + f"TESTBROKER-B,{PAN},equity,{HDFC},HDFCBANK,HDFC Bank Ltd,BUY,{day},"
            f"{qty_b},{px_b},{qty_b * px_b},0\n"
        ).encode(),
        "c": (
            CHAV_HEADER
            + f"TESTBROKER-A,{PAN},equity,{INFY},INFY,Infosys Ltd,BUY,2025-05-02,"
            "5,50,250,0\n"
        ).encode(),
    }
    outcomes = []
    for idx, order in enumerate(itertools.permutations(files)):
        cfg, conn = _setup(tmp_path / f"perm_{seed}_{idx}")
        for key in order:
            _import(conn, cfg, files[key], f"{key}.csv")
        ledger = load_ledger(conn)
        rep = replay_lots(ledger)
        holdings = sorted(
            (h.isin or "", h.units, h.cost_basis, h.cost_known)
            for h in compute_holdings(ledger, rep, pan=PAN)
        )
        twr = twr_and_series(
            ledger, date(2025, 4, 1), date(2026, 12, 10), pan=PAN, bucket="all"
        )
        series = [(p.as_of.isoformat(), str(p.portfolio_value), str(p.twr_pct)) for p in twr.points]
        outcomes.append((holdings, str(twr.twr_pct), series))
        conn.close()
    assert all(outcome == outcomes[0] for outcome in outcomes[1:])
    by_isin = {isin: units for isin, units, _cost, _known in outcomes[0][0]}
    assert by_isin[HDFC] == Decimal(qty_a + qty_b)
    assert by_isin[INFY] == Decimal("5")
