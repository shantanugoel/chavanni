"""Fixes from the two reviews of PR #160 (issue #138 batch 4).

All PANs, accounts and files here are made up.
"""

from __future__ import annotations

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


def test_twr_merger_outflow_unknown_value_leaves_old_holding_out_with_reason() -> None:
    ledger, old, _new = _merger_twr_ledger(
        new_rows=[("2025-06-10", "60", "1200"), ("2025-06-10", "30", "600")],
        old_missing_price=True,
    )
    left = returns_left_out(ledger, pan=t130.PAN)
    assert old in left.twr_ids
    assert "disposal_value_unknown" in left.twr_reasons.get(old, ())
    twr = twr_and_series(ledger, date(2023, 12, 1), date(2026, 12, 19), pan=t130.PAN)
    assert twr.twr_pct is not None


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
