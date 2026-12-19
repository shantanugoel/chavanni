"""Fourth batch of leftovers from issue #138. All PANs, names and statements are made up."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

import test_issue37_import_guidance as ig
import test_issue150_account_person as t150
import test_issue153_manual_account_person as t153
import test_nps_review143c as nps
from chavanni.core import clock
from chavanni.core.analytics.returns import (
    portfolio_cashflows,
    portfolio_totals,
    twr_and_series,
    xirr,
)
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots

PAN = ig.PAN
D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _insert_provident(
    conn,
    *,
    pan: str,
    kind: str,
    external_id: str,
    rows: list[tuple[str, str, int | str]],
    created_at: str = "2026-01-01",
) -> tuple[int, int]:
    if conn.execute("SELECT 1 FROM pans WHERE pan = ?", (pan,)).fetchone() is None:
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES (?, 'Me', 1, '2026-01-01')",
            (pan,),
        )
    acc = conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
        "VALUES (?, 'Made up', ?, ?, '2026-01-01')",
        (kind, external_id, pan),
    ).lastrowid
    inst = conn.execute(
        "INSERT INTO instruments (kind, name, metadata) VALUES (?, 'Provident fund', '{}')",
        (kind,),
    ).lastrowid
    for n, (event_type, day, amount) in enumerate(rows):
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
            "quantity, price, amount, fees, source_kind, dedup_key, detail, created_at) "
            "VALUES (?, ?, ?, ?, '1', ?, ?, '0', 'manual', ?, '{}', ?)",
            (event_type, acc, inst, day, str(amount), str(amount), f"k{n}", created_at),
        )
    return int(acc), int(inst)


# --------------------------------------------------------------------------------------
# 1. EPF/PPF: a withdrawal after a stated balance counts from that balance.
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["epf", "ppf"])
def test_provident_withdrawal_after_stated_balance_is_140_not_40(
    tmp_path: Path, kind: str
) -> None:
    cfg, conn = ig.setup(tmp_path)
    with write_tx(conn):
        _acc, inst = _insert_provident(
            conn,
            pan=PAN,
            kind=kind,
            external_id="P1",
            rows=[
                ("CONTRIBUTION", "2024-04-10", 100),
                ("VALUATION", "2025-03-31", 200),
                ("WITHDRAWAL", "2025-06-01", 60),
            ],
        )
    with ig.client_for(cfg, conn) as client:
        h = next(x for x in client.get("/api/holdings").json() if x["instrument_id"] == inst)
        assert D(h["market_value"]) == D("140")
        # The rows do not explain the stated 200, so what was paid in is still unknown.
        assert h["cost_basis"] is None and h["cost_known"] is False
        assert h["unrealized_gain"] is None
        assert "provident_invested_unknown" in h["quality_reasons"]

        ov = client.get("/api/overview").json()
        assert D(ov["net_worth"]) == D("140")
        assert ov["xirr_pct"] is not None and D(ov["xirr_pct"]) > D("0")

    # Historical dates: before the valuation, on the stated day and after the withdrawal.
    for as_of, want in (
        ("2024-04-11", D("100")),
        ("2025-03-31", D("200")),
        ("2025-06-02", D("140")),
    ):
        ledger = load_ledger(conn, as_of=date.fromisoformat(as_of))
        rows = compute_holdings(ledger, pan=PAN)
        assert D(rows[0].market_value) == want, as_of

    # XIRR and TWR use the corrected value: -100 on 2024-04-10, +60 on 2025-06-01,
    # +140 today.
    ledger = load_ledger(conn, as_of=date(2026, 12, 18))
    flows = portfolio_cashflows(ledger, pan=PAN, current_value=D("140"))
    assert flows == [
        (date(2024, 4, 10), D("-100")),
        (date(2025, 6, 1), D("60")),
        (date(2026, 12, 18), D("140")),
    ]
    assert xirr(flows).rate_pct == D("38.3")
    twr = twr_and_series(ledger, date(2024, 4, 10), date(2026, 12, 18), pan=PAN)
    assert twr.twr_pct == D("29.4") and twr.annualised is True
    conn.close()


@pytest.mark.parametrize("kind", ["epf", "ppf"])
def test_provident_single_pan_and_family_scope_and_known_proportional_withdrawal(
    tmp_path: Path, kind: str
) -> None:
    cfg, conn = ig.setup(tmp_path)
    other = "QQQQQ1111Q"
    with write_tx(conn):
        _, main_inst = _insert_provident(
            conn,
            pan=PAN,
            kind=kind,
            external_id="P1",
            rows=[
                ("CONTRIBUTION", "2024-04-10", 100),
                ("INTEREST", "2025-03-31", 50),
                ("VALUATION", "2025-04-01", 150),
                ("WITHDRAWAL", "2025-06-01", 60),
            ],
        )
        _, other_inst = _insert_provident(
            conn,
            pan=other,
            kind=kind,
            external_id="P2",
            rows=[
                ("CONTRIBUTION", "2024-04-10", 200),
                ("INTEREST", "2025-03-31", 40),
                ("WITHDRAWAL", "2025-06-01", 120),
            ],
        )
    with ig.client_for(cfg, conn) as client:
        from chavanni.core.pans import pan_ids

        pan_id = pan_ids(conn)[PAN]
        h = next(
            x
            for x in client.get(f"/api/holdings?pan_id={pan_id}").json()
            if x["instrument_id"] == main_inst
        )
        # 150 + 50 interest? The rows explain the stated 150: 100 paid + 50 interest.
        assert D(h["market_value"]) == D("90")
        assert D(h["cost_basis"]) == D("60")  # 100 - 100*60/150
        assert D(h["unrealized_gain"]) == D("30")
        assert D(h["unrealized_gain_pct"]) == D("50.0")
        assert h["xirr_pct"] is not None

        family = client.get("/api/holdings").json()
        by_inst = {x["instrument_id"]: x for x in family}
        assert D(by_inst[main_inst]["market_value"]) == D("90")
        assert D(by_inst[other_inst]["market_value"]) == D("120")
        assert D(by_inst[other_inst]["cost_basis"]) == D("100")  # 200 - 200*120/240
        ov = client.get("/api/overview").json()
        assert D(ov["net_worth"]) == D("210")
        assert ov["xirr_pct"] is not None
    conn.close()


def _provident_calculator(
    rows: list[tuple[int, str, str, int]]
) -> tuple[Decimal, Decimal | None]:
    """A simple calculator of the stated rule for random EPF/PPF rows.

    `rows` is (entry order, event type, date, amount). Same-day order is date, then opening,
    contribution, interest, withdrawal, and the last entered valuation.
    """
    phase = {"CONTRIBUTION": 1, "OPENING_LOT": 0, "INTEREST": 2, "WITHDRAWAL": 3, "VALUATION": 4}
    ordered = sorted(
        rows,
        key=lambda r: (r[2], phase[r[1]], r[0] if r[1] == "VALUATION" else 0, r[0]),
    )
    row_balance = D("0")
    offset = D("0")
    unexplained = D("0")
    invested = D("0")
    known = True
    for _order, event_type, _day, amount in ordered:
        a = D(amount)
        if event_type == "CONTRIBUTION":
            row_balance += a
            if known:
                invested += a
        elif event_type == "INTEREST":
            # Interest raises the balance; for invested it can explain a higher stated balance.
            row_balance += a
            if unexplained > 0:
                unexplained = max(D("0"), unexplained - a)
        elif event_type == "WITHDRAWAL":
            before = row_balance + offset
            if a > 0:
                if unexplained != 0 or a > before:
                    known = False
                elif known:
                    invested = max(D("0"), invested - invested * a / before)
            row_balance -= a
        elif event_type == "VALUATION":
            offset = a - row_balance
            unexplained = offset
    return row_balance + offset, (invested if known else None)


@pytest.mark.parametrize("kind", ["epf", "ppf"])
def test_seeded_random_provident_stated_balances_match_simple_calculator(
    tmp_path: Path, kind: str
) -> None:
    rng = random.Random(1384)
    for seq in range(8):
        cfg, conn = ig.setup(tmp_path / f"s{seq}")
        rows: list[tuple[str, str, int | str]] = []
        raw_rows: list[tuple[int, str, str, int]] = []
        used_days = set()
        for idx in range(rng.randint(10, 26)):
            # Mostly distinct days, with occasional same-day pairs (including two valuations).
            day = f"202{rng.choice([3, 4, 5])}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
            event_type = rng.choice(
                ["CONTRIBUTION", "INTEREST", "WITHDRAWAL", "VALUATION", "VALUATION"]
            )
            if event_type != "VALUATION" and (day, event_type) in used_days:
                day = f"202{rng.choice([3, 4, 5])}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
            used_days.add((day, event_type))
            amount = (
                rng.randint(1, 4000)
                if event_type == "VALUATION"
                else rng.randint(1, 600)
                if event_type in ("CONTRIBUTION", "WITHDRAWAL")
                else rng.randint(1, 200)
            )
            rows.append((event_type, day, amount))
            raw_rows.append((idx, event_type, day, amount))
        # Insert in a shuffled order: id is entry order, dates may be earlier than a valuation
        # already entered. The calculator sees the same entry order.
        order = list(range(len(rows)))
        rng.shuffle(order)
        rows = [rows[i] for i in order]
        raw_rows = [(pos, rows[pos][0], rows[pos][1], int(rows[pos][2])) for pos in range(len(rows))]
        with write_tx(conn):
            _, inst = _insert_provident(
                conn, pan=PAN, kind=kind, external_id="P1", rows=rows
            )
        want_value, want_cost = _provident_calculator(raw_rows)
        ledger = load_ledger(conn, as_of=date(2026, 12, 18))
        infos = compute_holdings(ledger, pan=PAN)
        if want_value <= 0:
            assert not infos
        else:
            (h,) = infos
            assert h.instrument_id == inst
            assert D(h.market_value) == want_value, (seq, rows)
            if want_cost is None:
                assert h.cost_basis is None and h.cost_known is False
            else:
                assert h.cost_known is True and D(h.cost_basis) == want_cost, (seq, rows)
        # Two stated balances on one day: the note names the last entered one.
        by_day: dict[str, list[int]] = {}
        for pos, event_type, day, amount in raw_rows:
            if event_type == "VALUATION":
                by_day.setdefault(day, []).append((pos, amount))
        notes = [h.quality_note or "" for h in infos]
        for day, vals in by_day.items():
            if len(vals) > 1:
                vals_ordered = sorted(vals, key=lambda x: x[0])
                winner = vals_ordered[-1][1]
                assert any(
                    day in note and str(winner) in note for note in notes
                ), (seq, day, vals, notes)
        conn.close()


# 2. Two stated balances on one day: the last entered or imported counts and the note says so.
def test_two_stated_balances_one_day_last_wins_and_note_says_which(
    tmp_path: Path,
) -> None:
    cfg, conn = ig.setup(tmp_path)
    with write_tx(conn):
        _, inst = _insert_provident(
            conn,
            pan=PAN,
            kind="ppf",
            external_id="P1",
            rows=[
                ("CONTRIBUTION", "2024-04-10", 100),
                ("VALUATION", "2025-03-31", 200),
                ("VALUATION", "2025-03-31", 250),
                ("WITHDRAWAL", "2025-06-01", 60),
            ],
        )
    with ig.client_for(cfg, conn) as client:
        h = next(x for x in client.get("/api/holdings").json() if x["instrument_id"] == inst)
        assert D(h["market_value"]) == D("190")
        note = h["quality_note"] or ""
        assert "2025-03-31" in note and "250" in note and "200" in note
        assert "counts" in note and "ignored" in note
        events = client.get("/api/events?limit=100").json()
        vals = [e for e in events if e["event_type"] == "VALUATION"]
        assert len(vals) == 2
        assert all("250" in e["quality_note"] and "counts" in e["quality_note"] for e in vals)
        assert all("250" in (e["quality"]["note"] or "") for e in vals)
    conn.close()


def test_stated_balance_order_is_the_same_after_undo_reread_and_archive(tmp_path: Path) -> None:
    from chavanni.core.ingest.pipeline import (
        commit_import,
        commit_reread_import,
        preview_import,
        reread_import_preview,
        reverse_import,
    )
    from chavanni.core.ledger_export import export_ledger_archive

    cfg, conn = ig.setup(tmp_path / "src")
    csv_header = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
    )
    raw = (
        csv_header
        + f"PPF-1,{PAN},ppf,,,PPF,CONTRIBUTION,2024-04-10,1,1,100,0\n"
        + f"PPF-1,{PAN},ppf,,,PPF,VALUATION,2025-03-31,1,200,200,0\n"
        + f"PPF-1,{PAN},ppf,,,PPF,VALUATION,2025-03-31,1,250,250,0\n"
    ).encode()
    prev = preview_import(conn, raw, "ppf.csv")
    res = commit_import(
        conn, cfg, prev, raw, pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts}
    )
    # Another import on the same instrument: undoing it keeps the order.
    other = (
        csv_header + f"PPF-1,{PAN},ppf,,,PPF,CONTRIBUTION,2025-06-01,1,10,10,0\n"
    ).encode()
    prev2 = preview_import(conn, other, "interest.csv")
    res2 = commit_import(
        conn, cfg, prev2, other, pan_confirmations={u.account_key: PAN for u in prev2.unconfirmed_accounts}
    )

    def value() -> Decimal:
        ledger = load_ledger(conn, as_of=date(2026, 12, 18))
        (h,) = compute_holdings(ledger, pan=PAN)
        return D(h.market_value)

    assert value() == D("260")  # 250 + 10 contribution
    reverse_import(conn, res2.import_file_id)
    assert value() == D("250")
    # Re-read the file holding both stated balances: still the second row that counts.
    preview, raw_bytes, context = reread_import_preview(conn, cfg, res.import_file_id)
    commit_reread_import(conn, cfg, preview, raw_bytes, context)
    assert value() == D("250")
    archive = export_ledger_archive(conn)
    src_conn = conn
    cfg2, dst_conn = ig.setup(tmp_path / "dst")
    prev_arc = preview_import(dst_conn, archive, "ledger.zip")
    commit_import(dst_conn, cfg2, prev_arc, archive)
    ledger = load_ledger(dst_conn, as_of=date(2026, 12, 18))
    (h,) = compute_holdings(ledger, pan=PAN)
    assert D(h.market_value) == D("250")
    assert "250" in (h.quality_note or "") and "200" in (h.quality_note or "")
    src_conn.close()
    dst_conn.close()


# --------------------------------------------------------------------------------------
# 4. Same-day purchase and outgoing move with the credit on a later day.
# --------------------------------------------------------------------------------------


def test_same_day_purchase_before_outgoing_move_credit_next_day() -> None:
    import test_original_cost_transfers_mergers as t130
    from chavanni.core.ledger.engine import replay_checkpoints

    b = t130.LedgerBook(as_of="2025-06-20")
    a = b.account("A", institution="CDSL")
    dest = b.account("B", institution="CDSL")
    inst = b.instrument("equity", "Moved Ltd", "INE000T04001")
    # The sender has no other units to give on the day it buys and sends.
    b.event("BUY", "2025-06-10", "10", "1000", acc=a, inst=inst, price="100")
    detail = {
        "cdsl_depository_txn": True,
        "description": "Off Market Transfer",
        "narration": "Off Market Transfer",
    }
    b.event(
        "TRANSFER_OUT",
        "2025-06-10",
        "10",
        "0",
        acc=a,
        inst=inst,
        detail=detail,
        source="cdsl_dpc9",
    )
    b.event(
        "TRANSFER_IN",
        "2025-06-11",
        "10",
        "0",
        acc=dest,
        inst=inst,
        detail={**detail, "cost_known": False, "acquired_known": False},
        source="cdsl_dpc9",
    )
    ledger = b.ledger()
    rep = replay_lots(ledger)
    assert not rep.unmatched_disposals
    (lot,) = rep.open_lots
    assert lot.account_id == dest and lot.remaining_units == D("10")
    assert lot.cost_known and lot.acquired_known and lot.remaining_cost == D("1000")
    # Units and lots on every day: 10 in the sender after the buy, then all 10 at the receiver.
    cps = replay_checkpoints(ledger, [date(2025, 6, 10), date(2025, 6, 11)])
    assert cps[(a, inst)][0][0] == D("0")
    assert cps[(dest, inst)][0][0] == D("0")
    assert cps[(a, inst)][1][0] == D("0")
    assert cps[(dest, inst)][1][0] == D("10")
    # A transfer whose sender has enough older units still consumes the oldest lots first.
    b2 = t130.LedgerBook(as_of="2025-06-20")
    a2 = b2.account("A2", institution="CDSL")
    d2 = b2.account("B2", institution="CDSL")
    inst2 = b2.instrument("equity", "Moved Two Ltd", "INE000T04002")
    b2.event("BUY", "2024-01-10", "10", "500", acc=a2, inst=inst2, price="50")
    b2.event("BUY", "2025-06-10", "10", "1000", acc=a2, inst=inst2, price="100")
    b2.event("TRANSFER_OUT", "2025-06-10", "10", "0", acc=a2, inst=inst2, detail=detail, source="cdsl_dpc9")
    b2.event(
        "TRANSFER_IN", "2025-06-11", "10", "0", acc=d2, inst=inst2,
        detail={**detail, "cost_known": False, "acquired_known": False}, source="cdsl_dpc9",
    )
    rep2 = replay_lots(b2.ledger())
    moved = [lot for lot in rep2.open_lots if lot.account_id == d2]
    left = [lot for lot in rep2.open_lots if lot.account_id == a2]
    assert [(lot.remaining_units, lot.acq_date) for lot in moved] == [(D("10"), date(2024, 1, 10))]
    assert [(lot.remaining_units, lot.acq_date) for lot in left] == [(D("10"), date(2025, 6, 10))]


# --------------------------------------------------------------------------------------
# 8. NPS Data Health: no second item asks for a cost that is already there.
# --------------------------------------------------------------------------------------


def test_nps_charge_and_known_contribution_then_change_has_one_cause(tmp_path: Path) -> None:
    client = nps._client(nps._cfg(tmp_path))
    inst_e = nps._contribute(
        client, day="2025-01-01", qty="50", price="20", name="Old E"
    )["instrument_id"]
    ch = nps._change(
        client,
        from_instrument_id=inst_e,
        units_out="60",
        units_in="60",
        day="2026-01-10",
        to_scheme_code="SM001004",
        to_asset_class="C",
        to_manager="SBI Pension Funds",
        confirm_shortfall=True,
    )
    assert ch.status_code == 200, ch.text
    inst_c = ch.json()["to_instrument_id"]
    charge = client.post(
        "/api/nps/charges",
        json={
            "pan": nps.PAN,
            "pran": nps.PRAN,
            "instrument_id": inst_c,
            "trade_date": "2026-02-10",
            "quantity": "60",
        },
        headers=nps.ORIGIN,
    )
    assert charge.status_code == 200, charge.text
    nps._contribute(
        client,
        day="2026-03-01",
        qty="100",
        price="30",
        scheme_code="SM001004",
        asset_class="C",
        name="SBI NPS Scheme C Tier I",
        manager="SBI Pension Funds",
    )
    ch2 = nps._change(
        client,
        from_instrument_id=inst_c,
        units_out="100",
        units_in="100",
        day="2026-04-10",
        to_scheme_code="SM001005",
        to_asset_class="G",
        to_manager="HDFC Pension Funds",
        confirm_shortfall=True,
    )
    assert ch2.status_code == 200, ch2.text
    inst_g = ch2.json()["to_instrument_id"]
    for iid in (inst_e, inst_c, inst_g):
        nps._set_nav(client, iid)
    dh = client.get("/api/data-health").json()
    causes = [
        i
        for i in dh["items"]
        if i["subject_kind"] == "instrument"
        and i["code"]
        in ("cost_unknown", "purchase_date_unknown", "unmatched_disposal", "disposal_value_unknown")
    ]
    assert len(causes) == 1, causes
    item = causes[0]
    assert "Old E" in (item.get("detail") or "")
    assert item.get("link_label") != "Enter cost & date"
    assert "drew on a contribution whose cost or purchase date is unknown" not in (
        item.get("detail") or ""
    )


# --------------------------------------------------------------------------------------
# 7. Undoing the first holder's joint statement keeps the units from the copy still there.
# --------------------------------------------------------------------------------------


def test_undo_first_holders_joint_statement_keeps_units_from_second_holders_copy(
    tmp_path: Path,
) -> None:
    from chavanni.core.ingest.pipeline import reverse_import
    from test_issue150_account_person import _demat_cas

    cfg, conn = t150.setup(tmp_path)
    owners = [
        t150.DematOwner(name="Aarav Sharma", PAN=t150.PAN),
        t150.DematOwner(name="Meera Sharma", PAN=t150.OTHER_PAN),
    ]
    may = _demat_cas("2026-05-31", owners=owners, shares=12)
    april = _demat_cas("2026-04-30", owners=owners[::-1], shares=10)
    with t150.patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=may
    ):
        _, first = t150.import_file(conn, cfg, b"%PDF-1.4 may", "may.pdf", pan=t150.PAN)
    with t150.patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=april
    ):
        preview = t150.preview_import(conn, b"%PDF-1.4 april", "april.pdf")
        assert preview.unconfirmed_accounts[0].is_secondary_joint_copy is True
        second = t150.commit_import(conn, cfg, preview, b"%PDF-1.4 april")
    joint_acc = t150.active_accounts(conn)[0][0]
    assert t150.units(conn, t150.HDFC, t150.PAN) == D("12")
    result = reverse_import(conn, first.import_file_id)
    # The April copy is still imported and now supplies its 10 units in the joint account.
    assert t150.units(conn, t150.HDFC, t150.PAN) == D("10")
    assert t150.units(conn, t150.HDFC, t150.OTHER_PAN) == D("0")
    assert t150.active_accounts(conn) == [(joint_acc, "demat", "CDSL", "1208160012345678", t150.PAN)]
    assert len(result.decisions) == 1, result.decisions
    decision = result.decisions[0]
    assert decision.filename == "april.pdf"
    assert decision.kind == "joint_copy"
    text = f"{decision.what_was_done} {decision.if_wrong}".lower()
    assert "joint" in text and "10" in decision.what_was_done
    # Undoing the copy too leaves nothing, as expected.
    reverse_import(conn, second.import_file_id)
    assert t150.units(conn, t150.HDFC, t150.PAN) == D("0")
    conn.close()


# --------------------------------------------------------------------------------------
# 5. A fund entry with a typed folio number made before its CAS.
# --------------------------------------------------------------------------------------


def _detailed_fund_cas(
    *,
    day: str,
    folio: str,
    tx_day: str,
    qty: int,
    amount: int,
    nav: int,
    isin: str,
    pan: str = PAN,
    amc: str = "PPFAS Mutual Fund",
):
    from casparser.enums import CASFileType, FileType, TransactionType
    from casparser.types import (
        CASData,
        Folio,
        InvestorInfo,
        Scheme,
        SchemeValuation,
        StatementPeriod,
        TransactionData,
    )

    scheme = Scheme(
        scheme="Parag Parikh Flexi Cap Fund - Direct Plan - Growth",
        rta_code="PP001",
        rta="CAMS",
        isin=isin,
        amfi="122639",
        open=D("0"),
        close=D(qty),
        close_calculated=D(qty),
        valuation=SchemeValuation(
            date=day, nav=D(nav), cost=D(amount), value=D(qty) * D(nav)
        ),
        transactions=[
            TransactionData(
                date=date.fromisoformat(tx_day),
                description="Purchase",
                amount=D(amount),
                units=D(qty),
                nav=D(nav),
                balance=D(qty),
                type=TransactionType.PURCHASE,
            )
        ],
    )
    return CASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": day}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        cas_type=CASFileType.DETAILED,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio=folio,
                amc=amc,
                name="Aarav Sharma",
                PAN=pan,
                schemes=[scheme],
            )
        ],
    )


@pytest.mark.parametrize("resolution", ["skip", "keep_both", "replace_existing"])
def test_manual_folio_entry_before_cas_uses_one_account_and_undo_keeps_the_entry(
    tmp_path: Path, resolution: str
) -> None:
    from chavanni.core.ingest.pipeline import (
        commit_import,
        preview_import,
        reverse_import,
    )

    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        r = t153.manual(
            client,
            pan=PAN,
            kind="mutual_fund",
            isin=t153.FUND_ISIN,
            ticker="PPFAS",
            name="Parag Parikh Flexi Cap Fund - Direct Plan - Growth",
            account_institution="",
            account_external_id="12345678/90",
            quantity="10",
            price="80",
            amount="800",
            trade_date="2025-04-10",
        )
        assert r.status_code == 200, r.text
        manual = r.json()
        assert manual["account_kind"] == "mf_folio"
    manual_acc = t153.active_accounts(conn)
    assert len(manual_acc) == 1 and manual_acc[0][1] == "mf_folio"
    manual_event_id = int(manual["event_id"])

    cas = _detailed_fund_cas(
        day="2025-04-30",
        folio="12345678/90",
        tx_day="2025-04-10",
        qty=10,
        amount=800,
        nav=80,
        isin=t153.FUND_ISIN,
    )
    raw = b"%PDF-1.4 cas-folio"
    with t153.patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
        return_value=cas,
    ):
        prev = preview_import(conn, raw, "cas-folio.pdf")
        conflicts = [d for d in prev.diff_events if d.status == "conflict"]
        assert len(conflicts) == 1, prev.diff_events
        assert conflicts[0].conflicting_event_id == manual_event_id
        assert len(prev.unconfirmed_accounts) == 1
        res = commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
            conflict_resolutions={conflicts[0].row_index: resolution},
        )
    # The CAS used the manual account; there is only one account, same id.
    assert len(t153.active_accounts(conn)) == 1
    assert t153.active_accounts(conn)[0][0] == manual["account_id"]
    active = conn.execute(
        "SELECT id, account_id FROM ledger_events WHERE event_type != 'REVERSAL' "
        "AND NOT EXISTS (SELECT 1 FROM ledger_events r WHERE r.event_type='REVERSAL' "
        "AND r.related_event_id = ledger_events.id) ORDER BY id"
    ).fetchall()
    if resolution == "skip":
        assert [int(r["id"]) for r in active] == [manual_event_id]
        assert t153.units(conn, t153.FUND_ISIN, PAN) == D("10")
    elif resolution == "keep_both":
        assert len(active) == 2
        assert all(int(r["account_id"]) == manual["account_id"] for r in active)
        assert t153.units(conn, t153.FUND_ISIN, PAN) == D("20")
    else:
        assert [int(r["id"]) for r in active] != [manual_event_id]
        assert t153.units(conn, t153.FUND_ISIN, PAN) == D("10")

    reverse_import(conn, res.import_file_id)
    assert len(t153.active_accounts(conn)) == 1
    assert t153.active_accounts(conn)[0][0] == manual["account_id"]
    assert t153.units(conn, t153.FUND_ISIN, PAN) == D("10")
    row = conn.execute(
        "SELECT account_id, event_type, trade_date, quantity, amount FROM ledger_events "
        "WHERE id = ? AND event_type != 'REVERSAL'",
        (manual_event_id,),
    ).fetchone()
    assert row is not None
    assert int(row["account_id"]) == manual["account_id"]
    assert row["event_type"] == "BUY" and row["trade_date"] == "2025-04-10"
    assert D(row["quantity"]) == D("10") and D(row["amount"]) == D("800")
    conn.close()


# --------------------------------------------------------------------------------------
# 6. Account numbers: leading zeros, fund house ISIN and depository numbers.
# --------------------------------------------------------------------------------------


def test_typed_number_leading_zeros_match_broker_and_folio_the_same_way(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        made = t153.manual(
            client,
            pan=PAN,
            account_external_id="0012345678",
            quantity="10",
            amount="1000",
        )
        assert made.status_code == 200, made.text
        broker_id = made.json()["account_id"]
        before = t153.counts(conn)
        # A typed number that matches only after dropping leading zeros asks instead of choosing.
        r = t153.manual(
            client,
            **{**t153.FUND_ENTRY, "account_external_id": "12345678"},
        )
        assert r.status_code == 400, r.text
        assert "Pick the right one" in r.json()["detail"]
        assert t153.counts(conn) == before
        # The exact number is used.
        r = t153.manual(
            client, **{**t153.FUND_ENTRY, "account_external_id": "0012345678"}
        )
        assert r.status_code == 200, r.text
        assert r.json()["account_id"] == broker_id
    conn.close()

    # The same for a folio padded with leading zeros.
    cfg2, conn2 = t153.setup(tmp_path / "folio")
    model = t153._summary_cas("2026-04-30", "0012345678/90", 10, pan=PAN)
    t153.import_file(
        conn2, cfg2, b"%PDF-1.4 folio-zero", "folio.pdf", pan=PAN, cas_model=model
    )
    folio_id = t153.active_accounts(conn2)[0][0]
    assert t153.active_accounts(conn2)[0][1] == "mf_folio"
    with t153.client_for(cfg2, conn2) as client:
        before = t153.counts(conn2)
        r = t153.manual(
            client,
            **{**t153.FUND_ENTRY, "account_external_id": "12345678/90"},
        )
        assert r.status_code == 400, r.text
        assert "Pick the right one" in r.json()["detail"]
        assert t153.counts(conn2) == before
        r = t153.manual(
            client, **{**t153.FUND_ENTRY, "account_external_id": "0012345678/90"}
        )
        assert r.status_code == 200, r.text
        assert r.json()["account_id"] == folio_id
    conn2.close()


def test_own_folio_only_used_for_isin_of_its_fund_house_even_alone(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    model = t153._summary_cas(
        "2026-04-30", "12345678", 10, pan=PAN, isin=t153.FUND_ISIN
    )
    t153.import_file(conn, cfg, b"%PDF-1.4 one-house", "one.pdf", pan=PAN, cas_model=model)
    folio_id = t153.active_accounts(conn)[0][0]
    with t153.client_for(cfg, conn) as client:
        # Another fund house's ISIN is not put in that folio, even when it is the only one.
        r = t153.manual(
            client,
            pan=PAN,
            kind="mutual_fund",
            isin=t153.HDFC_FUND_ISIN,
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
        assert t153.units(conn, t153.FUND_ISIN, PAN) == D("10")
        assert t153.units(conn, t153.HDFC_FUND_ISIN, PAN) == D("4")
        # Its own fund house's ISIN still uses the folio.
        r2 = t153.manual(
            client,
            pan=PAN,
            kind="mutual_fund",
            isin=t153.FUND_ISIN,
            ticker="PPFAS",
            name="Made Up Fund",
            account_external_id="12345678",
            quantity="5",
            price="50",
            amount="250",
            trade_date="2026-05-11",
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["account_id"] == folio_id
    conn.close()


@pytest.mark.parametrize("number", ["1208160012345678", "IN30051312345678"])
def test_depository_number_under_another_institution_is_a_real_number(
    tmp_path: Path, number: str
) -> None:
    cfg, conn = t153.setup(tmp_path)
    raw = t153.chavanni(
        t153.equity_row(number, PAN, "10", "2026-04-10", institution="Zerodha"),
        header=t153.csv_header(institution=True),
    )
    t153.import_file(conn, cfg, raw, "zerodha.csv", pan=PAN)
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 1 and accounts[0][2] == "Zerodha"
    before = t153.counts(conn)
    with t153.client_for(cfg, conn) as client:
        refused = t153.manual(
            client,
            pan=t153.OTHER_PAN,
            account_external_id=number,
            quantity="4",
            amount="400",
            trade_date="2026-05-10",
        )
        assert refused.status_code == 400, refused.text
        detail = refused.json()["detail"]
        assert "belongs to PAN ******234F" in detail
        assert "******111Q" in detail
        assert t153.counts(conn) == before
        own = t153.manual(
            client,
            pan=PAN,
            account_external_id=number,
            quantity="4",
            amount="400",
            trade_date="2026-05-10",
        )
        assert own.status_code == 200, own.text
        assert own.json()["account_id"] == accounts[0][0]
    assert t153.active_accounts(conn) == accounts
    assert t153.units(conn, t153.HDFC, PAN) == D("14")
    conn.close()


# --------------------------------------------------------------------------------------
# 3. Returns after an unlinked CAS SWITCH_IN_MERGER row.
# --------------------------------------------------------------------------------------


def test_unlinked_merger_cost_entered_is_money_in_on_entered_date() -> None:
    import test_original_cost_transfers_mergers as t130
    from chavanni.core.analytics.returns import returns_left_out

    b = t130.LedgerBook(as_of="2026-12-19")
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    new = b.instrument("mutual_fund", "New Fund", "INF000T09311")
    b.event("BUY", "2024-01-01", "50", "1000", acc=folio, inst=new, price="20")
    b.event(
        "SWITCH_IN_MERGER",
        "2025-06-15",
        "100",
        "800",
        acc=folio,
        inst=new,
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2019-05-01",
        },
    )
    b.price(new, "2026-12-19", "18")  # 150 units = 2700
    ledger = b.ledger()
    assert not returns_left_out(ledger, pan=t130.PAN).reasons
    holdings = compute_holdings(ledger, pan=t130.PAN)
    totals = portfolio_totals(ledger, holdings, pan=t130.PAN)
    assert D(totals.xirr.rate_pct) == D("8.0")
    flows = portfolio_cashflows(ledger, pan=t130.PAN, current_value=D("2700"))
    assert sorted(flows) == sorted(
        [
            (date(2019, 5, 1), D("-800")),
            (date(2024, 1, 1), D("-1000")),
            (date(2026, 12, 19), D("2700")),
        ]
    )


@pytest.mark.parametrize("old_has_out", [True, False])
def test_unlinked_merger_not_counted_twice_with_old_fund_purchase(
    old_has_out: bool,
) -> None:
    import test_original_cost_transfers_mergers as t130
    from chavanni.core.ledger.moves import match_fund_mergers

    b = t130.LedgerBook(as_of="2026-12-19")
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T09312")
    new = b.instrument("mutual_fund", "New Fund", "INF000T09313")
    b.event("BUY", "2019-05-01", "100", "800", acc=folio, inst=old, price="8")
    if old_has_out:
        # Too far before the credit to link (more than three days).
        b.event(
            "TRANSFER_OUT", "2025-06-01", "100", "0", acc=folio, inst=old,
            detail={"merger": True},
        )
    else:
        b.price(old, "2026-12-19", "8")
    b.event("BUY", "2024-01-01", "50", "1000", acc=folio, inst=new, price="20")
    b.event(
        "SWITCH_IN_MERGER", "2025-06-15", "100", "800", acc=folio, inst=new,
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2019-05-01",
        },
    )
    b.price(new, "2026-12-19", "18")
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in == {}
    holdings = compute_holdings(ledger, pan=t130.PAN)
    totals = portfolio_totals(ledger, holdings, pan=t130.PAN)
    flows = portfolio_cashflows(
        ledger, pan=t130.PAN,
        current_value=sum((h.market_value for h in holdings if h.market_value is not None), D("0")),
    )
    nonzero = [(d, a) for d, a in flows if a != 0]
    if old_has_out:
        # A real, still-unlinked merged-out fund is the old fund: one -800 only.
        assert sorted(nonzero) == sorted(
            [
                (date(2019, 5, 1), D("-800")),
                (date(2024, 1, 1), D("-1000")),
                (date(2026, 12, 19), D("2700")),
            ]
        )
        expected = xirr(flows)
        assert totals.xirr.rate_pct == expected.rate_pct == D("8.0")
    else:
        # An ordinary purchase is not a merged-out fund, so the entered cost counts too.
        assert sorted(nonzero) == sorted(
            [
                (date(2019, 5, 1), D("-800")),
                (date(2019, 5, 1), D("-800")),
                (date(2024, 1, 1), D("-1000")),
                (date(2026, 12, 19), D("3500")),
            ]
        )
        assert totals.xirr.rate_pct == xirr(flows).rate_pct


@pytest.mark.parametrize("linked", [True, False])
def test_merger_row_is_an_inflow_when_old_fund_left_out_of_returns(linked: bool) -> None:
    import test_original_cost_transfers_mergers as t130
    from chavanni.core.analytics.returns import returns_left_out
    from chavanni.core.ledger.moves import match_fund_mergers

    b = t130.LedgerBook(as_of="2026-12-19")
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Gift Fund", "INF000T09314")
    new = b.instrument("mutual_fund", "New Gift Fund", "INF000T09315")
    b.event("BUY", "2024-01-01", "300", "3000", acc=folio, inst=old, price="10")
    b.event("TRANSFER_OUT", "2024-03-01", "100", "0", acc=folio, inst=old)  # unvalued gift
    out_day = "2024-06-03" if linked else "2024-05-01"
    b.event("TRANSFER_OUT", out_day, "200", "0", acc=folio, inst=old, detail={"merger": True})
    b.event("BUY", "2024-01-01", "50", "1000", acc=folio, inst=new, price="20")
    b.event(
        "SWITCH_IN_MERGER", "2024-06-03", "100", "0", acc=folio, inst=new,
        detail={"cost_known": False, "acquired_known": False},
    )
    b.price(new, "2026-12-19", "30")
    ledger = b.ledger()
    assert bool(match_fund_mergers(ledger).out_to_in) is linked
    left = returns_left_out(ledger, pan=t130.PAN)
    assert "disposal_value_unknown" in left.reasons.get(old, ())
    assert new not in left.twr_ids
    twr = twr_and_series(ledger, date(2024, 1, 1), date(2026, 12, 19), pan=t130.PAN)
    assert twr.twr_pct == D("14.6")


def test_unlinked_merger_with_two_possible_old_funds_is_left_out_and_says_so() -> None:
    import test_original_cost_transfers_mergers as t130
    from chavanni.core.analytics.returns import returns_left_out

    b = t130.LedgerBook(as_of="2026-12-19")
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old1 = b.instrument("mutual_fund", "Old One", "INF000T09316")
    old2 = b.instrument("mutual_fund", "Old Two", "INF000T09317")
    new = b.instrument("mutual_fund", "New Fund", "INF000T09318")
    b.event("BUY", "2019-05-01", "100", "800", acc=folio, inst=old1, price="8")
    b.event("BUY", "2019-05-01", "50", "800", acc=folio, inst=old2, price="16")
    b.event("TRANSFER_OUT", "2025-06-01", "100", "0", acc=folio, inst=old1, detail={"merger": True})
    b.event("TRANSFER_OUT", "2025-06-01", "50", "0", acc=folio, inst=old2, detail={"merger": True})
    b.price(old1, "2026-12-19", "8")
    b.price(old2, "2026-12-19", "16")
    b.event("BUY", "2024-01-01", "50", "1000", acc=folio, inst=new, price="20")
    b.event(
        "SWITCH_IN_MERGER", "2025-06-15", "100", "800", acc=folio, inst=new,
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2019-05-01",
        },
    )
    b.price(new, "2026-12-19", "18")
    ledger = b.ledger()
    left = returns_left_out(ledger, pan=t130.PAN)
    assert "fund_merger_unlinked" in left.reasons.get(new, ())
    holdings = compute_holdings(ledger, pan=t130.PAN)
    holding = next(h for h in holdings if h.instrument_id == new)
    assert holding.xirr_pct is None
    assert "fund_merger_unlinked" in holding.xirr_left_out_reasons
    assert "merger" in (holding.xirr_note or "").lower()
    assert holding.xirr_note is not None and "not linked" in holding.xirr_note.lower()
    # The holding quality also carries the reason, in plain words.
    from chavanni.core.ledger.quality import holding_quality, reason_spec

    (h,) = [h for h in holdings if h.instrument_id == new]
    q = holding_quality(ledger, h, pan=t130.PAN)
    codes = {r.code for r in q.reasons}
    assert "fund_merger_unlinked" in codes
    assert "more than one old fund" in reason_spec("fund_merger_unlinked").explanation.lower()
