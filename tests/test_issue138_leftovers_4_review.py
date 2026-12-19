"""Fixes from the two reviews of PR #160 (issue #138 batch 4).

All PANs, accounts and files here are made up.
"""

from __future__ import annotations

import random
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
    MutualFund,
    NSDLCASData,
    Scheme,
    SchemeValuation,
    StatementPeriod,
    TransactionData,
    TransactionType,
)
from fastapi.testclient import TestClient

import test_issue37_import_guidance as ig
import test_issue138_leftovers_4 as b4
import test_issue153_manual_account_person as t153
import test_original_cost_transfers_mergers as t130
from chavanni.core import clock
from chavanni.core.analytics.returns import (
    portfolio_cashflows,
    portfolio_totals,
    returns_left_out,
    twr_and_series,
)
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.pipeline import (
    commit_import,
    preview_import,
    reverse_import,
)
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.tax.gains import realized_gains

PAN = t153.PAN
OTHER_PAN = t153.OTHER_PAN
HDFC = t153.HDFC
REL = "INE002A01018"
FUND_ISIN = t153.FUND_ISIN
HDFC_FUND_ISIN = t153.HDFC_FUND_ISIN
D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


# --------------------------------------------------------------------------------------
# 1. Hand fund entries and Chavanni CSV fund rows use the same account.
# --------------------------------------------------------------------------------------

FUND_CSV_HEADER = (
    "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,institution\n"
)


def _fund_manual(
    client: TestClient,
    *,
    pan: str = PAN,
    account: str,
    institution: str = "",
    event_type: str = "BUY",
    qty: str = "10",
    day: str = "2025-04-10",
):
    return t153.manual(
        client,
        pan=pan,
        kind="mutual_fund",
        isin=FUND_ISIN,
        ticker="PPFAS",
        name="Made Up Fund",
        account_institution=institution,
        account_external_id=account,
        event_type=event_type,
        trade_date=day,
        quantity=qty,
        price="100",
        amount=str(D(qty) * D("100")),
        fees="0",
    )


def _fund_csv(
    account: str,
    *,
    pan: str = PAN,
    event_type: str = "BUY",
    qty: str = "10",
    day: str = "2025-04-10",
    institution: str = "",
) -> bytes:
    row = (
        account,
        pan,
        "mutual_fund",
        FUND_ISIN,
        "PPFAS",
        "Made Up Fund",
        event_type,
        day,
        qty,
        "100",
        str(D(qty) * D("100")),
        "0",
        institution,
    )
    return FUND_CSV_HEADER.encode() + (",".join(row) + "\n").encode()


def _units(conn, isin: str = FUND_ISIN, pan: str | None = PAN) -> Decimal:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return sum(
        (h.units for h in compute_holdings(ledger, rep, pan=pan) if h.isin == isin),
        D("0"),
    )


def _unmatched(conn, pan: str = PAN) -> int:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return len(rep.unmatched_disposals)


@pytest.mark.parametrize(
    ("account", "institution", "expected_kind"),
    [
        ("Groww", "", "demat"),
        ("My funds", "", "demat"),
        ("AB1234", "", "demat"),
        ("12345678/90", "", "mf_folio"),
    ],
)
@pytest.mark.parametrize("manual_first", [True, False])
def test_hand_fund_entry_and_csv_fund_row_use_one_account(
    tmp_path: Path,
    account: str,
    institution: str,
    expected_kind: str,
    manual_first: bool,
) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        if manual_first:
            r = _fund_manual(
                client, account=account, institution=institution, qty="10", day="2025-04-10"
            )
            assert r.status_code == 200, r.text
            assert r.json()["account_kind"] == expected_kind
            t153.import_file(
                conn,
                cfg,
                _fund_csv(account, event_type="SELL", qty="4", day="2026-06-10", institution=institution),
                "sell.csv",
                pan=PAN,
            )
        else:
            t153.import_file(
                conn,
                cfg,
                _fund_csv(account, event_type="BUY", qty="10", day="2025-04-10", institution=institution),
                "buy.csv",
                pan=PAN,
            )
            r = _fund_manual(
                client, account=account, institution=institution, event_type="SELL",
                qty="4", day="2026-06-10",
            )
            assert r.status_code == 200, r.text
    assert len(t153.active_accounts(conn)) == 1, t153.active_accounts(conn)
    assert t153.active_accounts(conn)[0][1] == expected_kind
    assert _units(conn) == D("6")
    assert _unmatched(conn) == 0
    conn.close()


def test_hand_fund_entry_and_csv_use_existing_folio_with_that_name(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    # A folio account of this person already carries the text "Groww".
    t153.import_file(
        conn,
        cfg,
        b"%PDF-1.4 groww-folio",
        "groww.pdf",
        pan=PAN,
        cas_model=t153._summary_cas("2026-04-30", "Groww", 10, pan=PAN),
    )
    folio_id = t153.active_accounts(conn)[0][0]
    assert t153.active_accounts(conn)[0][1] == "mf_folio"
    with t153.client_for(cfg, conn) as client:
        # CSV first, then hand entry; both must use that folio account.
        t153.import_file(
            conn,
            cfg,
            _fund_csv("Groww", event_type="BUY", qty="5", day="2026-05-10"),
            "groww-buy.csv",
            pan=PAN,
        )
        r = _fund_manual(
            client, account="Groww", event_type="SELL", qty="2", day="2026-06-10"
        )
        assert r.status_code == 200, r.text
        assert r.json()["account_id"] == folio_id
    assert len(t153.active_accounts(conn)) == 1
    assert _units(conn) == D("13")  # 10 from CAS + 5 - 2
    assert _unmatched(conn) == 0
    conn.close()


def _zerodha_mf_tradebook(*rows: tuple[str, str, str, str, str, str]) -> bytes:
    header = (
        "Tradebook for AB1234\n"
        "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
    )
    body = "".join(
        f"{sym},{isin},{day},NSE,MF,{side},{qty},{price},{tid}\n"
        for sym, isin, day, side, qty, price, tid in rows
    )
    return (header + body).encode()


def test_hand_fund_entry_uses_zerodha_mf_tradebook_account(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    t153.import_file(
        conn,
        cfg,
        _zerodha_mf_tradebook(("PPFAS", FUND_ISIN, "2025-04-10", "buy", "5", "100.00", "T1")),
        "tb1.csv",
        pan=PAN,
    )
    accounts = t153.active_accounts(conn)
    assert accounts[0][2] == "Zerodha" and accounts[0][3] == "ZERODHA-AB1234"
    with t153.client_for(cfg, conn) as client:
        r = _fund_manual(
            client, account="ZERODHA-AB1234", institution="Zerodha",
            qty="10", day="2025-05-10",
        )
        assert r.status_code == 200, r.text
        assert r.json()["account_id"] == accounts[0][0]
    t153.import_file(
        conn,
        cfg,
        _zerodha_mf_tradebook(("PPFAS", FUND_ISIN, "2026-06-10", "sell", "12", "100.00", "T2")),
        "tb2.csv",
        pan=PAN,
    )
    assert len(t153.active_accounts(conn)) == 1
    assert _units(conn) == D("3")
    assert _unmatched(conn) == 0
    conn.close()


# --------------------------------------------------------------------------------------
# Joint statements, undo and two second-holder copies.
# --------------------------------------------------------------------------------------


def _joint_demat_cas(
    day: str,
    owners: list[DematOwner],
    holdings: list[tuple[str, str, str, int]],
    *,
    bo_id: str = "1208160012345678",
) -> NSDLCASData:
    equities = [
        Equity(
            name=name,
            isin=isin,
            num_shares=D(qty),
            price=D("100"),
            value=D(qty) * D("100"),
            symbol=symbol,
            exchange="NSE",
        )
        for isin, name, symbol, qty in holdings
    ]
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": day}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Joint Demat",
                type="CDSL Demat Account",
                dp_id=bo_id[:8],
                client_id=bo_id[8:],
                folios=1,
                balance=sum((D(qty) * D("100") for _i, _n, _s, qty in holdings), D("0")),
                owners=owners,
                equities=equities,
                mutual_funds=[],
                bonds=[],
            )
        ],
    )


def _joint_folio_cas(day: str, folio: str, units: int, *, pan: str, isin: str = FUND_ISIN) -> CASData:
    close = D(units)
    scheme = Scheme(
        scheme="Made Up Fund - Direct Plan - Growth",
        rta_code="PP001",
        rta="CAMS",
        isin=isin,
        amfi="122639",
        open=D("0"),
        close=close,
        close_calculated=close,
        valuation=SchemeValuation(
            date=day, nav=D("88"), cost=close * D("80"), value=close * D("88")
        ),
        transactions=[],
    )
    return CASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": day}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        cas_type=CASFileType.SUMMARY,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio=folio,
                amc="PPFAS Mutual Fund",
                name="Aarav & Meera Joint",
                PAN=pan,
                schemes=[scheme],
            )
        ],
    )


def _import_cas(conn, cfg, raw: bytes, model, name: str, *, pan: str | None = None):
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model
    ):
        prev = preview_import(conn, raw, name)
        confirmations = (
            {u.account_key: pan for u in prev.unconfirmed_accounts} if pan is not None else {}
        )
        answers = {g.group_key: "add" for g in prev.depository_groups if g.needs_answer}
        result = commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations=confirmations,
            depository_answers=answers or None,
        )
    return prev, result


def _add_hand_hdfc(conn, cfg, *, qty: str = "2", day: str = "2026-04-10") -> None:
    client = t153.client_for(cfg, conn)
    with client:
        r = t153.manual(
            client,
            pan=PAN,
            account_external_id="1208160012345678",
            kind="equity",
            isin=HDFC,
            ticker="HDFCBANK",
            name="HDFC Bank Ltd",
            event_type="BUY",
            trade_date=day,
            quantity=qty,
            price="100",
            amount=str(D(qty) * D("100")),
            fees="0",
        )
        assert r.status_code == 200, r.text


def _add_csv_hdfc(conn, cfg, *, qty: str = "2", day: str = "2026-04-10") -> None:
    line = (
        f"account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        f"amount,fees\n1208160012345678,{PAN},Zerodha,equity,{HDFC},HDFCBANK,HDFC Bank Ltd,"
        f"BUY,{day},{qty},100,{D(qty) * D('100')},0\n"
    ).encode()
    t153.import_file(conn, cfg, line, "hand.csv", pan=PAN)


@pytest.mark.parametrize("entry_kind", ["manual", "csv"])
def test_joint_statement_is_not_skipped_whole_by_hand_or_csv_row(
    tmp_path: Path, entry_kind: str
) -> None:
    cfg, conn = t153.setup(tmp_path)
    if entry_kind == "manual":
        _add_hand_hdfc(conn, cfg)
    else:
        _add_csv_hdfc(conn, cfg)
    owners = [
        DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
        DematOwner(name="Aarav Sharma", PAN=PAN),
    ]
    model = _joint_demat_cas(
        "2026-04-30",
        owners,
        [(HDFC, "HDFC Bank Ltd", "HDFCBANK", 12), (REL, "Reliance Industries Ltd", "RELIANCE", 50)],
    )
    raw = b"%PDF-1.4 joint-cas"
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model
    ):
        prev = preview_import(conn, raw, "joint.pdf")
        assert prev.unconfirmed_accounts[0].is_secondary_joint_copy is False
        assert all(d.status != "duplicate" for d in prev.diff_events), prev.diff_events
        assert prev.new_count == 2, prev.diff_events
        commit_import(conn, cfg, prev, raw)
    assert t153.units(conn, HDFC, PAN) == D("12")
    assert t153.units(conn, REL, PAN) == D("50")
    assert len(t153.active_accounts(conn)) == 1
    rec = compute_reconcile(load_ledger(conn), pan=PAN)
    assert {r.instrument_id for r in rec} >= {
        int(conn.execute("SELECT id FROM instruments WHERE isin=?", (HDFC,)).fetchone()[0]),
        int(conn.execute("SELECT id FROM instruments WHERE isin=?", (REL,)).fetchone()[0]),
    }
    conn.close()


def test_joint_folio_statement_is_not_skipped_whole_by_hand_entry(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        r = _fund_manual(client, account="12345678/90", qty="2", day="2026-04-10")
        assert r.status_code == 200, r.text
    model = _joint_folio_cas("2026-04-30", "12345678/90", 12, pan=OTHER_PAN)
    raw = b"%PDF-1.4 joint-folio"
    _prev, _res = _import_cas(conn, cfg, raw, model, "joint-folio.pdf", pan=OTHER_PAN)
    assert t153.units(conn, FUND_ISIN, PAN) == D("12")
    assert t153.units(conn, FUND_ISIN, OTHER_PAN) == D("0")
    conn.close()


@pytest.mark.parametrize("entry_kind", ["manual", "csv"])
@pytest.mark.parametrize("entry_after_copy", [False, True])
def test_undo_first_holder_joint_statement_keeps_copy_units_with_other_row(
    tmp_path: Path, entry_kind: str, entry_after_copy: bool
) -> None:
    cfg, conn = t153.setup(tmp_path)
    owners = [
        DematOwner(name="Aarav Sharma", PAN=PAN),
        DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
    ]
    may = _joint_demat_cas(
        "2026-05-31", owners, [(HDFC, "HDFC Bank Ltd", "HDFCBANK", 12)]
    )
    april = _joint_demat_cas(
        "2026-04-30", owners[::-1], [(HDFC, "HDFC Bank Ltd", "HDFCBANK", 10)]
    )
    _, may_res = _import_cas(conn, cfg, b"%PDF-1.4 may", may, "may.pdf", pan=PAN)
    if not entry_after_copy:
        if entry_kind == "manual":
            _add_hand_hdfc(conn, cfg)
        else:
            _add_csv_hdfc(conn, cfg)
    _import_cas(conn, cfg, b"%PDF-1.4 april", april, "april.pdf")
    if entry_after_copy:
        if entry_kind == "manual":
            _add_hand_hdfc(conn, cfg)
        else:
            _add_csv_hdfc(conn, cfg)
    result = reverse_import(conn, may_res.import_file_id)
    assert t153.units(conn, HDFC, PAN) == D("10")
    assert result.decisions, result.decisions
    text = " ".join(
        f"{d.filename} {d.what_was_done} {d.if_wrong}" for d in result.decisions
    ).lower()
    assert "april.pdf" in text and "joint" in text
    conn.close()


def _joint_pair(day: str, units: int) -> NSDLCASData:
    owners = [
        DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
        DematOwner(name="Aarav Sharma", PAN=PAN),
    ]
    return _joint_demat_cas(
        day, owners, [(HDFC, "HDFC Bank Ltd", "HDFCBANK", units)]
    )


def _run_newest_copy_case(root: Path, steps: list[tuple[str, str]]) -> tuple[Decimal, int]:
    cfg, conn = t153.setup(root)
    files: dict[str, tuple[int, str, int]] = {}
    all_specs = {
        "A": (_joint_demat_cas("2026-05-31", [
            DematOwner(name="Aarav Sharma", PAN=PAN),
            DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
        ], [(HDFC, "HDFC Bank Ltd", "HDFCBANK", 12)]), "may.pdf", PAN),
        "April": (_joint_pair("2026-04-30", 10), "april.pdf", None),
        "June": (_joint_pair("2026-06-30", 13), "june.pdf", None),
    }
    raw_counter = 0
    for action, key in steps:
        if action == "import":
            raw_counter += 1
            model, name, pan = all_specs[key]
            raw = f"%PDF-1.4 {raw_counter}-{name}".encode()
            _, res = _import_cas(conn, cfg, raw, model, name, pan=pan)
            files[key] = (res.import_file_id, name, 0)
        elif action == "undo":
            reverse_import(conn, files[key][0])
    units = t153.units(conn, HDFC, pan=None)
    decisions = len(
        [
            r
            for r in conn.execute("SELECT 1 FROM user_actions").fetchall()
        ]
    )
    conn.close()
    return units, decisions


@pytest.mark.parametrize("steps", [
    [("import", "A"), ("import", "April"), ("import", "June"), ("undo", "A")],
    [("import", "A"), ("import", "June"), ("import", "April"), ("undo", "A")],
    [("import", "A"), ("import", "April"), ("undo", "A"), ("import", "June")],
    [("import", "April"), ("import", "June")],
    [("import", "June"), ("import", "April")],
])
def test_undo_joint_copies_newest_statement_date_wins(
    tmp_path: Path, steps: list[tuple[str, str]]
) -> None:
    units, _ = _run_newest_copy_case(tmp_path, steps)
    assert units == D("13")


@pytest.mark.parametrize("order", [
    [("import", "A"), ("import", "April"), ("import", "April2"), ("undo", "A")],
    [("import", "A"), ("import", "April2"), ("import", "April"), ("undo", "A")],
])
def test_undo_joint_copies_same_statement_date_does_not_depend_on_import_order(
    tmp_path: Path, order: list[tuple[str, str]]
) -> None:
    cfg, conn = t153.setup(tmp_path)
    a = _joint_demat_cas("2026-05-31", [
        DematOwner(name="Aarav Sharma", PAN=PAN),
        DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
    ], [(HDFC, "HDFC Bank Ltd", "HDFCBANK", 12)])
    april = _joint_pair("2026-04-30", 10)
    april2 = _joint_pair("2026-04-30", 10)
    models = {"A": (a, "may.pdf", PAN), "April": (april, "april.pdf", None), "April2": (april2, "april2.pdf", None)}
    ids: dict[str, int] = {}
    for n, (action, key) in enumerate(order):
        if action == "import":
            model, name, pan = models[key]
            _, res = _import_cas(conn, cfg, f"%PDF-1.4 same-{n}-{name}".encode(), model, name, pan=pan)
            ids[key] = res.import_file_id
        else:
            reverse_import(conn, ids[key])
    assert t153.units(conn, HDFC, pan=None) == D("10")
    conn.close()


# --------------------------------------------------------------------------------------
# 3. TWR for unlinked / unknown-cost mergers.
# --------------------------------------------------------------------------------------


def _merger_twr_ledger(
    *,
    new_rows: list[tuple[str, str, str, str]],
    old_missing_price: bool = False,
    old_cost_unknown: bool = False,
    old_out_type: str = "SWITCH_OUT_MERGER",
    old_out_day: str = "2025-06-10",
    old_out_amount: str = "1800",
    old_out_detail: dict | None = None,
):
    b = t130.LedgerBook(as_of="2026-12-19")
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T09340")
    new = b.instrument("mutual_fund", "New Fund", "INF000T09341")
    if old_cost_unknown:
        b.event(
            "OPENING_LOT", "2023-12-01", "180", "0", acc=folio, inst=old,
            detail={"opening_balance_only": True, "cost_known": False, "acquired_known": False},
        )
    else:
        b.event(
            "BUY", "2023-12-01", "180", "1800", acc=folio, inst=old,
            price="0" if old_missing_price else "10",
        )
    b.event("BUY", "2024-01-01", "50", "1000", acc=folio, inst=new, price="20")
    if not old_missing_price:
        b.price(old, "2023-12-01", "10")
        b.price(old, "2025-06-10", "10")
    b.price(old, "2026-12-19", "10")
    b.price(new, "2024-01-01", "20")
    b.price(new, "2026-12-19", "20")
    b.event(
        old_out_type, old_out_day, "180", old_out_amount, acc=folio, inst=old,
        detail=old_out_detail or ({"merger": True} if old_out_type == "TRANSFER_OUT" else {}),
    )
    for day, qty, amount in new_rows:
        b.event(
            "SWITCH_IN_MERGER", day, qty, amount, acc=folio, inst=new,
            detail={"cost_known": False, "acquired_known": False},
        )
    return b.ledger(), old, new


@pytest.mark.parametrize(
    "case",
    ["two_credit_rows", "five_days_apart", "old_cost_unknown", "transfer_out_with_amount"],
)
def test_twr_merger_outflow_at_market_value_is_flat_zero(case: str) -> None:
    if case == "two_credit_rows":
        ledger, old, new = _merger_twr_ledger(
            new_rows=[("2025-06-10", "60", "1200"), ("2025-06-10", "30", "600")]
        )
    elif case == "five_days_apart":
        ledger, old, new = _merger_twr_ledger(
            new_rows=[("2025-06-15", "90", "1800")]
        )
    elif case == "old_cost_unknown":
        ledger, old, new = _merger_twr_ledger(
            new_rows=[("2025-06-10", "90", "1800")], old_cost_unknown=True
        )
    else:
        ledger, old, new = _merger_twr_ledger(
            new_rows=[("2025-06-10", "90", "1800")], old_out_type="TRANSFER_OUT"
        )
    twr = twr_and_series(ledger, date(2023, 12, 1), date(2026, 12, 19), pan=t130.PAN)
    assert twr.twr_pct == D("0.0")


def test_twr_merger_outflow_missing_old_price_is_flat_zero() -> None:
    ledger, _old, _new = _merger_twr_ledger(
        new_rows=[("2025-06-10", "60", "1200"), ("2025-06-10", "30", "600")],
        old_missing_price=True,
    )
    twr = twr_and_series(ledger, date(2023, 12, 1), date(2026, 12, 19), pan=t130.PAN)
    assert twr.twr_pct == D("0.0")


# --------------------------------------------------------------------------------------
# 5. Interest after a stated balance is added to it.
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["epf", "ppf"])
@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (
            [
                ("CONTRIBUTION", "2024-04-10", 100),
                ("VALUATION", "2025-03-31", 200),
                ("INTEREST", "2026-03-31", 16),
            ],
            216,
        ),
        (
            [
                ("OPENING_LOT", "2024-04-10", 1000),
                ("VALUATION", "2025-03-31", 1500),
                ("INTEREST", "2026-03-31", 120),
            ],
            1620,
        ),
        (
            [
                ("VALUATION", "2025-03-31", 5000),
                ("INTEREST", "2026-03-31", 400),
            ],
            5400,
        ),
        (
            [
                ("CONTRIBUTION", "2024-04-10", 100),
                ("VALUATION", "2025-03-31", 200),
                ("WITHDRAWAL", "2025-06-01", 60),
                ("INTEREST", "2026-03-31", 20),
            ],
            160,
        ),
    ],
)
def test_interest_after_stated_balance_is_added_to_balance(
    tmp_path: Path, kind: str, rows: list[tuple[str, str, int]], expected: int
) -> None:
    cfg, conn = ig.setup(tmp_path)
    with write_tx(conn):
        _, inst = b4._insert_provident(
            conn, pan=PAN, kind=kind, external_id="P1", rows=rows
        )
    ledger = load_ledger(conn, as_of=date(2026, 12, 18))
    (h,) = [h for h in compute_holdings(ledger, pan=PAN) if h.instrument_id == inst]
    assert D(h.market_value) == D(expected)
    conn.close()


# --------------------------------------------------------------------------------------
# 6. Entered merger cost: linked mergers and ordinary purchases are not old funds.
# --------------------------------------------------------------------------------------


def _base_issue_merger_book() -> tuple[t130.LedgerBook, int, int, int]:
    b = t130.LedgerBook(as_of="2026-12-19")
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old_like = b.instrument("mutual_fund", "New Fund", "INF000T09350")
    b.event("BUY", "2024-01-01", "50", "1000", acc=folio, inst=old_like, price="20")
    b.event(
        "SWITCH_IN_MERGER", "2025-06-15", "100", "800", acc=folio, inst=old_like,
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2019-05-01",
        },
    )
    b.price(old_like, "2026-12-19", "18")  # 150 units = 2700
    return b, folio, old_like, 0


def test_entered_merger_cost_is_ignored_when_linked_merger_or_purchase_is_not_old_fund() -> None:
    # Unrelated linked merger of 2021 (1,000 in Jan 2020, now 1,800): expected 8.4%.
    b, folio, _same, _ = _base_issue_merger_book()
    a = b.instrument("mutual_fund", "Other Old", "INF000T09351")
    bb = b.instrument("mutual_fund", "Other New", "INF000T09352")
    b.event("BUY", "2020-01-01", "100", "1000", acc=folio, inst=a, price="10")
    b.event("TRANSFER_OUT", "2021-06-01", "100", "1000", acc=folio, inst=a, detail={"merger": True})
    b.event(
        "SWITCH_IN_MERGER", "2021-06-01", "100", "1000", acc=folio, inst=bb,
        detail={"cost_known": True, "acquired_known": True, "original_acq_date": "2020-01-01"},
    )
    b.price(bb, "2026-12-19", "18")  # 100 units = 1,800
    ledger = b.ledger()
    holdings = compute_holdings(ledger, pan=t130.PAN)
    totals = portfolio_totals(ledger, holdings, pan=t130.PAN)
    assert totals.xirr.rate_pct == D("8.4")
    flows = portfolio_cashflows(ledger, pan=t130.PAN)
    assert any(d == date(2019, 5, 1) and amt == D("-800") for d, amt in flows)

    # An ordinary purchase on the same day for the same 800, still held, now 1,600: 8.7%.
    b2, folio2, _same2, _ = _base_issue_merger_book()
    other = b2.instrument("mutual_fund", "Ordinary Fund", "INF000T09353")
    b2.event("BUY", "2019-05-01", "100", "800", acc=folio2, inst=other, price="8")
    b2.price(other, "2026-12-19", "16")  # 1,600
    ledger2 = b2.ledger()
    holdings2 = compute_holdings(ledger2, pan=t130.PAN)
    totals2 = portfolio_totals(ledger2, holdings2, pan=t130.PAN)
    assert totals2.xirr.rate_pct == D("8.7")
    flows2 = portfolio_cashflows(ledger2, pan=t130.PAN)
    assert sum(1 for d, amt in flows2 if d == date(2019, 5, 1) and amt == D("-800")) == 2


# Similar-number refusal when the exact number was typed.
def test_exact_number_typed_uses_exact_match_and_not_similar_refusal(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        r = t153.manual(
            client, pan=PAN, account_external_id="0012345678", quantity="10", amount="1000"
        )
        assert r.status_code == 200, r.text
    t153.import_file(
        conn,
        cfg,
        b"%PDF-1.4 exact-folio",
        "cas.pdf",
        pan=PAN,
        cas_model=t153._summary_cas("2026-04-30", "12345678", 10, pan=PAN),
    )
    folio_row = next(a for a in t153.active_accounts(conn) if a[1] == "mf_folio")
    with t153.client_for(cfg, conn) as client:
        r = t153.manual(
            client,
            **{**t153.FUND_ENTRY, "account_external_id": "12345678"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["account_id"] == folio_row[0]
    conn.close()


def test_new_folio_for_other_fund_house_when_only_similar_folio_exists(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    t153.import_file(
        conn,
        cfg,
        b"%PDF-1.4 other-folio",
        "ppfas.pdf",
        pan=PAN,
        cas_model=t153._summary_cas(
            "2026-04-30", "0012345678", 10, pan=PAN, isin=FUND_ISIN
        ),
    )
    folio_id = t153.active_accounts(conn)[0][0]
    with t153.client_for(cfg, conn) as client:
        r = t153.manual(
            client,
            pan=PAN,
            kind="mutual_fund",
            isin=HDFC_FUND_ISIN,
            ticker="HDFC",
            name="Made Up HDFC Fund",
            account_external_id="12345678",
            quantity="4",
            price="100",
            amount="400",
            trade_date="2026-05-10",
        )
        assert r.status_code == 200, r.text
        assert r.json()["account_id"] != folio_id
        assert t153.units(conn, HDFC_FUND_ISIN, PAN) == D("4")
        assert t153.units(conn, FUND_ISIN, PAN) == D("10")
    conn.close()


# --------------------------------------------------------------------------------------
# Fix check of batch 4: new findings 1-5.
# --------------------------------------------------------------------------------------


def _fund_csv_bytes(rows: list[tuple[str, ...]]) -> bytes:
    return FUND_CSV_HEADER.encode() + b"".join(
        (",".join(str(x) for x in row) + "\n").encode() for row in rows
    )


def _demat_fund_cas(day: str, owners: list[DematOwner], units: int, *, bo_id: str = "1208160012345678") -> NSDLCASData:
    mf = MutualFund(
        name="Made Up Fund",
        isin=FUND_ISIN,
        amfi="122639",
        type="Equity Scheme",
        balance=D(units),
        nav=D("100"),
        value=D(units) * D("100"),
    )
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": day}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Zerodha Broking",
                type="CDSL Demat Account",
                dp_id=bo_id[:8],
                client_id=bo_id[8:],
                folios=1,
                balance=D(units) * D("100"),
                owners=owners,
                equities=[],
                mutual_funds=[mf],
                bonds=[],
            )
        ],
    )


def _fund_holding(conn, isin: str = FUND_ISIN):
    ledger = load_ledger(conn)
    return ledger, compute_holdings(ledger, pan=PAN)


@pytest.mark.parametrize("entry_kind", ["manual", "csv"])
@pytest.mark.parametrize("institution", ["", "Zerodha"])
@pytest.mark.parametrize("cas_first", [False, True])
def test_depository_number_fund_entry_is_never_a_folio_and_is_not_counted_twice(
    tmp_path: Path, entry_kind: str, institution: str, cas_first: bool
) -> None:
    cfg, conn = t153.setup(tmp_path)
    cas = _demat_fund_cas("2025-04-30", [DematOwner(name="Aarav Sharma", PAN=PAN)], 10)
    entry_day = "2025-04-10"
    if cas_first:
        _import_cas(conn, cfg, b"%PDF-1.4 dep-cas-first", cas, "dep-cas.pdf")
        if entry_kind == "manual":
            with t153.client_for(cfg, conn) as client:
                r = _fund_manual(client, account="1208160012345678", institution=institution, qty="10", day=entry_day)
                assert r.status_code == 200, r.text
                assert r.json()["account_kind"] == "demat"
        else:
            t153.import_file(
                conn,
                cfg,
                _fund_csv("1208160012345678", qty="10", day=entry_day, institution=institution),
                "dep-buy.csv",
                pan=PAN,
            )
    else:
        if entry_kind == "manual":
            with t153.client_for(cfg, conn) as client:
                r = _fund_manual(client, account="1208160012345678", institution=institution, qty="10", day=entry_day)
                assert r.status_code == 200, r.text
                assert r.json()["account_kind"] == "demat"
        else:
            t153.import_file(
                conn,
                cfg,
                _fund_csv("1208160012345678", qty="10", day=entry_day, institution=institution),
                "dep-buy.csv",
                pan=PAN,
            )
        _import_cas(conn, cfg, b"%PDF-1.4 dep-cas-after", cas, "dep-cas.pdf")
    inst_id = int(conn.execute("SELECT id FROM instruments WHERE isin=?", (FUND_ISIN,)).fetchone()[0])
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-17', 'manual', '100')",
            (inst_id,),
        )
    ledger, holdings = _fund_holding(conn)
    hs = [h for h in holdings if h.isin == FUND_ISIN]
    assert len(hs) == 1, hs
    h = hs[0]
    assert h.units == D("10")
    assert h.market_value == D("1000")
    assert h.cost_basis == D("1000")
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 1 and accounts[0][1] != "mf_folio"
    assert len(ledger.accounts) == 1
    conn.close()


@pytest.mark.parametrize(
    ("first", "second"),
    [("Main", "Main"), ("मेरा खाता", "पिताजी"), ("मेरा खाता", "मेरा खाता"), ("A-1", "A1"), ("1", "1")],
)
@pytest.mark.parametrize("mode", ["one_file", "zerodha_first", "groww_first"])
def test_csv_fund_rows_with_different_institutions_are_two_accounts(
    tmp_path: Path, mode: str, first: str, second: str
) -> None:
    cfg, conn = t153.setup(tmp_path)
    rows = [
        ("F1", PAN, "mutual_fund", FUND_ISIN, "PPFAS", "Made Up Fund", "BUY", "2025-01-10", "10", "50", "500", "0", "Zerodha"),
        ("Main", PAN, "mutual_fund", FUND_ISIN, "PPFAS", "Made Up Fund", "BUY", "2025-02-10", "10", "100", "1000", "0", "Groww"),
        ("Main", PAN, "mutual_fund", FUND_ISIN, "PPFAS", "Made Up Fund", "SELL", "2026-06-10", "10", "120", "1200", "0", "Groww"),
    ]
    rows = [(name, *row[1:]) for name, row in zip((first, second, second), rows, strict=True)]
    if mode == "one_file":
        t153.import_file(conn, cfg, _fund_csv_bytes(rows), "institutions.csv", pan=PAN)
    elif mode == "zerodha_first":
        t153.import_file(conn, cfg, _fund_csv_bytes([rows[0]]), "z.csv", pan=PAN)
        t153.import_file(conn, cfg, _fund_csv_bytes(rows[1:]), "g.csv", pan=PAN)
    else:
        t153.import_file(conn, cfg, _fund_csv_bytes(rows[1:]), "g.csv", pan=PAN)
        t153.import_file(conn, cfg, _fund_csv_bytes([rows[0]]), "z.csv", pan=PAN)
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 2, accounts
    assert {a[2] for a in accounts} == {"Zerodha", "Groww"}
    ledger = load_ledger(conn)
    report = realized_gains(ledger, "2026-27", PAN)
    rows_out = [r for r in report.rows if r.isin == FUND_ISIN]
    assert len(rows_out) == 1
    assert rows_out[0].gain == D("200")
    cost_left = sum(
        (h.cost_basis for h in compute_holdings(ledger, pan=PAN) if h.isin == FUND_ISIN and h.units > 0),
        D("0"),
    )
    assert cost_left == D("500")
    conn.close()


@pytest.mark.parametrize(
    ("first", "second", "accounts"),
    [
        ("मेरा खाता", "पिताजी", 2),
        ("மணி", "മണി", 2),
        ("A-1", "A1", 2),
        ("मेरा 12345678", "पिता 12345678", 2),
        ("मेरा खाता", "मेरा  खाता", 1),
        ("My Funds", "my funds", 1),
        ("1208160012345678", "12081600-12345678", 1),
        ("1234567/8", "1234567 / 8", 1),
    ],
)
def test_names_without_an_institution_are_compared_as_text(
    tmp_path: Path, first: str, second: str, accounts: int
) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        for name, day in ((first, "2025-01-10"), (second, "2025-02-10")):
            assert _fund_manual(client, account=name, qty="10", day=day).status_code == 200
    assert len(t153.active_accounts(conn)) == accounts
    conn.close()


def test_typed_account_rule_table(tmp_path: Path) -> None:
    from chavanni.core.ingest.accounts import resolve_typed_account

    cases: list[tuple[str, str, str, str, str, bool]] = []
    # (label, typed, existing_kind, existing_institution, existing_owner, expected_match)
    kinds = [
        (
            "depository",
            "1208160012345678",
            "demat",
            "CDSL",
            {"same": "CDSL", "another": "Zerodha", "none": ""},
            lambda name_exists, owner: True,
        ),
        (
            "folio",
            "12345678/90",
            "mf_folio",
            "PPFAS Mutual Fund",
            {"same": "PPFAS Mutual Fund", "another": "HDFC Mutual Fund", "none": ""},
            lambda name_exists, owner: True,
        ),
        (
            "name",
            "Groww",
            "demat",
            "Zerodha",
            {"same": "Zerodha", "another": "Groww", "none": ""},
            lambda name_exists, owner: name_exists == "same" or name_exists == "none",
        ),
    ]
    for label, typed, existing_kind, existing_inst, _inst_by_given, match_rule in kinds:
        for given in ("same", "another", "none"):
            for existing_owner in ("same", "other"):
                expected = existing_owner == "same" and match_rule(given, existing_owner)
                cases.append((label, typed, existing_kind, existing_inst, f"{given}:{existing_owner}", expected))
    for label, typed, existing_kind, existing_inst, combo, expected in cases:
        given, existing_owner = combo.split(":")
        cfg, conn = t153.setup(tmp_path / f"{label}-{given}-{existing_owner}")
        owner = PAN if existing_owner == "same" else OTHER_PAN
        inst_key = {"same": existing_inst, "another": {"depository": "Zerodha", "folio": "HDFC Mutual Fund", "name": "Groww"}[label], "none": ""}[given]
        # Seed the existing account directly; this test is about the one shared rule.
        with write_tx(conn):
            for pan in (PAN, OTHER_PAN):
                conn.execute("INSERT OR IGNORE INTO pans (pan, label, created_at) VALUES (?, 'Test', '2026-01-01T00:00:00+00:00')", (pan,))
            cur = conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, owner_confirmed_at, status, created_at) "
                "VALUES (?, ?, ?, ?, 'single', NULL, 'active', '2026-01-01T00:00:00+00:00')",
                (existing_kind, existing_inst, typed, owner),
            )
            existing_id = int(cur.lastrowid)
        acc, row = resolve_typed_account(
            conn,
            pan=PAN,
            inst_kind="mutual_fund",
            institution=inst_key,
            external_id=typed,
            file_isins=[FUND_ISIN],
        )
        if expected:
            assert row is not None and int(row["id"]) == existing_id, (label, given, existing_owner)
        else:
            assert row is None, (label, given, existing_owner, acc)
            # A named non-folio account with an institution keeps its own institution; a real
            # folio or depository number keeps its own kind.
            if label == "name":
                assert acc.kind == "demat"
                assert acc.institution == (inst_key or "Broker")
            elif label == "folio":
                assert acc.kind == "mf_folio"
            else:
                assert acc.kind == "demat"
        conn.close()


# Findings 3 and 4: review tables.
def test_twr_after_entering_one_or_both_merger_costs_is_flat_zero(tmp_path: Path) -> None:
    old_isin = "INF000T09340"
    new_isin = "INF000T09341"
    rows = [
        ("F1", PAN, "mutual_fund", old_isin, "OLD", "Old Fund", "BUY", "2023-12-01", "180", "10", "1800", "0", ""),
        ("F1", PAN, "mutual_fund", new_isin, "NEW", "New Fund", "BUY", "2024-01-01", "50", "20", "1000", "0", ""),
        ("F1", PAN, "mutual_fund", old_isin, "OLD", "Old Fund", "SWITCH_OUT_MERGER", "2025-06-10", "180", "10", "1800", "0", ""),
        ("F1", PAN, "mutual_fund", new_isin, "NEW", "New Fund", "SWITCH_IN_MERGER", "2025-06-10", "60", "20", "1200", "0", ""),
        ("F1", PAN, "mutual_fund", new_isin, "NEW", "New Fund", "SWITCH_IN_MERGER", "2025-06-10", "30", "20", "600", "0", ""),
    ]
    for mode in ("none", "first", "both"):
        cfg, conn = t153.setup(tmp_path / mode)
        t153.import_file(conn, cfg, _fund_csv_bytes(rows), "merger.csv", pan=PAN)
        with write_tx(conn):
            for isin, price in ((old_isin, "10"), (new_isin, "20")):
                inst_id = conn.execute("SELECT id FROM instruments WHERE isin=?", (isin,)).fetchone()[0]
                conn.execute(
                    "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-18', 'manual', ?)",
                    (int(inst_id), price),
                )
        new_ids = [
            int(r[0])
            for r in conn.execute(
                "SELECT le.id FROM ledger_events le JOIN instruments i ON i.id=le.instrument_id "
                "WHERE i.isin=? AND le.event_type='SWITCH_IN_MERGER' ORDER BY le.id",
                (new_isin,),
            ).fetchall()
        ]
        with t153.client_for(cfg, conn) as client:
            patch_ids = new_ids[:2] if mode == "both" else new_ids[:1] if mode == "first" else []
            for eid in patch_ids:
                r = client.patch(
                    f"/api/events/{eid}",
                    json={"cost_known": True, "amount": "1200" if eid == new_ids[0] else "600", "acquired_on": "2023-12-01"},
                    headers=t153.ORIGIN,
                )
                assert r.status_code == 200, r.text
        ledger = load_ledger(conn)
        twr = twr_and_series(ledger, date(2023, 12, 1), date(2026, 12, 19), pan=PAN)
        assert twr.twr_pct == D("0.0"), (mode, twr.twr_pct, returns_left_out(ledger, pan=PAN))
        left = returns_left_out(ledger, pan=PAN)
        assert not left.twr_reasons, (mode, left.twr_reasons)
        conn.close()


def _issue_old_merger_ledger(mode: str):
    b, folio, _same, _ = _base_issue_merger_book()
    a = b.instrument("mutual_fund", "Other Old", "INF000T09351")
    bb = b.instrument("mutual_fund", "Other New", "INF000T09352")
    b.event("BUY", "2020-01-01", "100", "1000", acc=folio, inst=a, price="10")
    b.event("TRANSFER_OUT", "2021-06-01", "100", "1000", acc=folio, inst=a, detail={"merger": True})
    detail = {"cost_known": True, "acquired_known": True, "original_acq_date": "2020-01-01"}
    if mode == "linked":
        b.event("SWITCH_IN_MERGER", "2021-06-01", "100", "1000", acc=folio, inst=bb, detail=detail)
    elif mode == "two_rows":
        b.event("SWITCH_IN_MERGER", "2021-06-01", "60", "600", acc=folio, inst=bb, detail=detail)
        b.event("SWITCH_IN_MERGER", "2021-06-01", "40", "400", acc=folio, inst=bb, detail=detail)
    else:
        b.event("SWITCH_IN_MERGER", "2021-06-06", "100", "1000", acc=folio, inst=bb, detail=detail)
    b.price(bb, "2026-12-19", "18")
    return b.ledger(), bb


@pytest.mark.parametrize("mode", ["linked", "two_rows", "five_days"])
def test_other_merger_xirr_review_cases(mode: str) -> None:
    ledger, bb = _issue_old_merger_ledger(mode)
    holdings = compute_holdings(ledger, pan=t130.PAN)
    totals = portfolio_totals(ledger, holdings, pan=t130.PAN)
    left = returns_left_out(ledger, pan=t130.PAN)
    if mode == "linked":
        assert totals.xirr.rate_pct == D("8.4")
        assert not left.reasons
    else:
        # The app must show the hand figure, or leave the 2021 merger's new holding out with
        # the reason; never a silently wrong figure.
        if bb in left.reasons:
            assert "corporate_action_side" in left.reasons[bb]
        else:
            assert totals.xirr.rate_pct == D("8.4"), (mode, totals.xirr.rate_pct, left.reasons)


@pytest.mark.parametrize("own_purchase", [False, True])
@pytest.mark.parametrize("mode", ["linked", "two_rows", "five_days"])
def test_xirr_of_a_fund_merged_twice_is_not_a_loss(mode: str, own_purchase: bool) -> None:
    """Every price stays 10, so the return is 0.0 whichever funds are left out."""
    b = t130.LedgerBook(as_of="2026-12-19")
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    x, a, bb, c = (
        b.instrument("mutual_fund", name, f"INF000T0940{n}")
        for n, name in enumerate(("Fund X", "Fund A", "Fund B", "Fund C"))
    )
    for inst in (x, a):
        b.event("BUY", "2019-01-01", "100", "1000", acc=folio, inst=inst, price="10")
    if own_purchase:
        b.event("BUY", "2022-01-03", "50", "500", acc=folio, inst=bb, price="10")
    b.event("SWITCH_OUT_MERGER", "2021-06-01", "100", "1000", acc=folio, inst=a)
    b.event("SWITCH_IN_MERGER", "2021-06-01", "100", "1000", acc=folio, inst=bb)
    total = 150 if own_purchase else 100
    b.event("SWITCH_OUT_MERGER", "2024-06-03", str(total), str(total * 10), acc=folio, inst=bb)
    day = "2024-06-08" if mode == "five_days" else "2024-06-03"
    for units in (total - 40, 40) if mode == "two_rows" else (total,):
        b.event("SWITCH_IN_MERGER", day, str(units), str(units * 10), acc=folio, inst=c)
    b.price(x, "2026-12-19", "10")
    b.price(c, "2026-12-19", "10")
    ledger = b.ledger()
    totals = portfolio_totals(ledger, compute_holdings(ledger, pan=t130.PAN), pan=t130.PAN)
    left = returns_left_out(ledger, pan=t130.PAN)
    assert totals.xirr.rate_pct == D("0.0"), left.reasons
    if mode != "linked":
        assert {a, bb, c} <= set(left.reasons)


# --------------------------------------------------------------------------------------
# Finding 5: joint statements and undo, including detailed statements of different periods.
# --------------------------------------------------------------------------------------


def _joint_detailed_folio_cas(
    period_from: str,
    period_to: str,
    folio: str,
    *,
    pan: str | None,
    transactions: list[tuple[str, str, str, str]],
) -> CASData:
    txns = []
    for day, kind, units, amount in transactions:
        day_d = date.fromisoformat(day)
        txns.append(
            TransactionData(
                date=day_d,
                description=f"{kind} {units}",
                amount=D(amount),
                units=D(units),
                nav=(D(amount) / D(units)) if D(units) else D("0"),
                type=TransactionType.PURCHASE if kind == "BUY" else TransactionType.REDEMPTION,
            )
        )
    close = D("0")
    scheme = Scheme(
        scheme="Made Up Fund - Direct Plan - Growth",
        rta_code="PP001",
        rta="CAMS",
        isin=FUND_ISIN,
        amfi="122639",
        open=close,
        close=close,
        close_calculated=close,
        valuation=SchemeValuation(date=period_to, nav=D("100"), cost=D("0"), value=D("0")),
        transactions=txns,
    )
    folio_kwargs = {"PAN": pan} if pan is not None else {}
    return CASData(
        statement_period=StatementPeriod(**{"from": period_from, "to": period_to}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        cas_type=CASFileType.DETAILED,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio=folio,
                amc="PPFAS Mutual Fund",
                name="Aarav & Meera Joint",
                schemes=[scheme],
                **folio_kwargs,
            )
        ],
    )


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ([("import", "B1"), ("import", "B2")], D("13")),
        ([("import", "A"), ("import", "B1"), ("import", "B2"), ("undo", "A")], D("13")),
        ([("import", "A"), ("import", "B2"), ("import", "B1"), ("undo", "A")], D("13")),
        (
            [
                ("import", "A"),
                ("import", "B1"),
                ("import", "B2"),
                ("import", "B3"),
                ("undo", "A"),
            ],
            D("9"),
        ),
    ],
)
def test_undo_first_holder_joint_statement_with_detailed_periods(
    tmp_path: Path, steps: list[tuple[str, str]], expected: Decimal
) -> None:
    cfg, conn = t153.setup(tmp_path)
    misc = "12345678/90"
    specs = {
        "A": (
            _joint_detailed_folio_cas(
                "2026-01-01",
                "2026-06-30",
                misc,
                pan=PAN,
                transactions=[
                    ("2026-01-15", "BUY", "10", "1000"),
                    ("2026-05-15", "BUY", "3", "300"),
                ],
            ),
            "a.pdf",
            PAN,
        ),
        "B1": (
            _joint_detailed_folio_cas(
                "2026-01-01",
                "2026-03-31",
                misc,
                pan=OTHER_PAN,
                transactions=[("2026-01-15", "BUY", "10", "1000")],
            ),
            "b1.pdf",
            None,
        ),
        "B2": (
            _joint_detailed_folio_cas(
                "2026-04-01",
                "2026-06-30",
                misc,
                pan=OTHER_PAN,
                transactions=[("2026-05-15", "BUY", "3", "300")],
            ),
            "b2.pdf",
            None,
        ),
        "B3": (
            _joint_detailed_folio_cas(
                "2026-07-01",
                "2026-09-30",
                misc,
                pan=OTHER_PAN,
                transactions=[("2026-07-15", "SELL", "4", "500")],
            ),
            "b3.pdf",
            None,
        ),
    }
    ids: dict[str, int] = {}
    for n, (action, key) in enumerate(steps):
        if action == "import":
            model, name, pan = specs[key]
            _, res = _import_cas(
                conn,
                cfg,
                f"%PDF-1.4 detailed-{n}-{name}".encode(),
                model,
                name,
                pan=pan,
            )
            ids[key] = res.import_file_id
        else:
            reverse_import(conn, ids[key])
    assert t153.units(conn, FUND_ISIN, pan=None) == expected
    assert _unmatched(conn) == 0
    conn.close()


@pytest.mark.parametrize("seed", range(20))
def test_random_joint_statements_after_undo_equal_fresh_import_of_remaining(
    tmp_path: Path, seed: int
) -> None:
    misc = "12345678/90"
    specs = {
        "A_detailed": (
            _joint_detailed_folio_cas(
                "2026-01-01",
                "2026-06-30",
                misc,
                pan=PAN,
                transactions=[
                    ("2026-01-15", "BUY", "10", "1000"),
                    ("2026-05-15", "BUY", "3", "300"),
                ],
            ),
            "a-detailed.pdf",
            PAN,
        ),
        "B1_detailed": (
            _joint_detailed_folio_cas(
                "2026-01-01",
                "2026-03-31",
                misc,
                pan=OTHER_PAN,
                transactions=[("2026-01-15", "BUY", "10", "1000")],
            ),
            "b1-detailed.pdf",
            None,
        ),
        "B2_detailed": (
            _joint_detailed_folio_cas(
                "2026-04-01",
                "2026-06-30",
                misc,
                pan=OTHER_PAN,
                transactions=[("2026-05-15", "BUY", "3", "300")],
            ),
            "b2-detailed.pdf",
            None,
        ),
        "B3_detailed": (
            _joint_detailed_folio_cas(
                "2026-07-01",
                "2026-09-30",
                misc,
                pan=OTHER_PAN,
                transactions=[("2026-07-15", "SELL", "4", "500")],
            ),
            "b3-detailed.pdf",
            None,
        ),
        "A_summary_jun": (
            _joint_folio_cas("2026-06-30", misc, 13, pan=PAN),
            "a-jun.pdf",
            PAN,
        ),
        "B_summary_mar": (
            _joint_folio_cas("2026-03-31", misc, 10, pan=OTHER_PAN),
            "b-mar.pdf",
            None,
        ),
        "B_summary_jun": (
            _joint_folio_cas("2026-06-30", misc, 13, pan=OTHER_PAN),
            "b-jun.pdf",
            None,
        ),
        "B_summary_sep": (
            _joint_folio_cas("2026-09-30", misc, 9, pan=OTHER_PAN),
            "b-sep.pdf",
            None,
        ),
    }
    rng = random.Random(seed)
    chosen = rng.sample(list(specs), rng.randint(2, 5))
    cfg1, conn1 = t153.setup(tmp_path / "undo")
    imported: list[tuple[str, int]] = []
    for n, key in enumerate(chosen):
        model, name, pan = specs[key]
        _, res = _import_cas(
            conn1,
            cfg1,
            f"%PDF-1.4 seed{seed}-{n}-{name}".encode(),
            model,
            name,
            pan=pan,
        )
        imported.append((key, res.import_file_id))
    undone_pos = rng.randrange(len(imported))
    reverse_import(conn1, imported[undone_pos][1])
    state_after_undo = _holdings_state(conn1)
    conn1.close()

    remaining = [item for i, item in enumerate(imported) if i != undone_pos]
    cfg2, conn2 = t153.setup(tmp_path / "fresh")
    for n, (key, _old_id) in enumerate(remaining):
        model, name, pan = specs[key]
        _import_cas(
            conn2,
            cfg2,
            f"%PDF-1.4 seed{seed}-{n}-{name}".encode(),
            model,
            name,
            pan=pan,
        )
    state_fresh = _holdings_state(conn2)
    conn2.close()
    assert state_after_undo == state_fresh, (seed, chosen, undone_pos)


def _holdings_state(conn) -> list[tuple[str | None, Decimal, Decimal | None]]:
    ledger = load_ledger(conn)
    return sorted(
        (h.isin, h.units, h.cost_basis)
        for h in compute_holdings(ledger, pan=None)
        if h.units > 0
    )
