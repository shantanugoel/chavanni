"""Fix round for PR #136 (issue #125): statement bonus credit link, warning window, CAS bonus.

All PANs, names, statements and figures are made up.
"""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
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

from chavanni.core.analytics.returns import twr_and_series
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.corporate_actions import CorporateActionError, parse_draft
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.ledger.quality import holding_quality, is_bonus_credit
from chavanni.core.tax.bonus_stripping import (
    statement_bonus_credit_prefills,
    statement_bonus_difference_notes,
    unlinked_statement_bonus_credits,
)
from chavanni.core.tax.gains import has_approaching_ltcg_lot, realized_gains, tax_harvesting
from tests.support.corporate_action_world import PAN_A, World

D = Decimal
PAN = "ABCDE1234F"


@pytest.fixture
def world(tmp_path: Path):
    w = World(tmp_path)
    yield w
    w.conn.close()


def _action(
    w: World,
    inst: int,
    *,
    ex: str = "2025-06-01",
    record: str | None = "2025-06-01",
    allotment: str | None = "2025-06-03",
    num: str = "1",
    den: str = "1",
) -> int:
    with write_tx(w.conn):
        return int(
            w.conn.execute(
                """
                INSERT INTO corporate_actions (
                    instrument_id, action_kind, ex_date, record_date, allotment_date,
                    ratio_num, ratio_den, source, created_at
                ) VALUES (?, 'BONUS', ?, ?, ?, ?, ?, 'manual', '2026-01-01')
                """,
                (inst, ex, record, allotment, num, den),
            ).lastrowid
        )


def _bonus_credit(
    w: World,
    acc: int,
    inst: int,
    on: str,
    qty: str,
    *,
    narration: str = "Bonus Issue",
) -> int:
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


def _gains(w: World, as_of: date, fy: str = "2025-26"):
    return realized_gains(load_ledger(w.conn, as_of=as_of), fy, PAN_A)


@pytest.mark.parametrize("sell_date", ["2025-06-02", "2025-06-03", "2025-06-04"])
def test_sale_before_or_on_credit_date_warns_and_saved_bonus_ignores_loss(
    world: World, sell_date: str
) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-10", "100", "20000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    world.sell(world.acc_a, inst, sell_date, "100", "10000")
    as_of = max(date.fromisoformat(sell_date), date(2025, 6, 3)) + __import__("datetime").timedelta(days=1)
    gains = _gains(world, as_of)
    row = next(r for r in gains.rows if r.sell_date == date.fromisoformat(sell_date))
    assert row.bonus_stripping_pending is True
    assert row.gain == D("-10000.00")
    assert row.bonus_stripping_note and "not settled" in row.bonus_stripping_note
    assert "bonus_stripping" in row.rule_ids
    assert row.rule_evidence == "unverified"

    _action(world, inst)
    after = _gains(world, as_of)
    row2 = next(r for r in after.rows if r.sell_date == date.fromisoformat(sell_date))
    assert row2.gain == D("0.00")
    assert row2.bonus_stripping_loss_ignored == D("10000.00")
    (bonus,) = [lot for lot in replay_lots(load_ledger(world.conn, as_of=as_of)).open_lots]
    assert bonus.bonus_stripping_adjustment == D("10000")


def test_prefill_does_not_guess_dates_or_ratio_with_recent_sale_and_saved_bonus_repairs_it(
    world: World,
) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-01", "100", "10000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    world.sell(world.acc_a, inst, "2025-06-02", "40", "2000")
    world.sell(world.acc_a, inst, "2025-07-01", "60", "3000")
    ledger = load_ledger(world.conn, as_of=date(2025, 7, 2))
    (prefill,) = statement_bonus_credit_prefills(
        ledger, instrument_id=inst, pan=PAN_A
    )
    assert prefill.allotment_date == date(2025, 6, 3)
    assert prefill.ex_date in (None, "")
    assert prefill.record_date is None
    assert (prefill.ratio_num, prefill.ratio_den) == ("", "")

    _action(world, inst, ex="2025-06-01", record="2025-06-01", allotment="2025-06-03")
    gains = _gains(world, date(2025, 7, 2))
    assert [(r.sell_date, r.gain, r.bonus_stripping_loss_ignored) for r in gains.rows] == [
        (date(2025, 6, 2), D("0.00"), D("2000.00")),
        (date(2025, 7, 1), D("0.00"), D("3000.00")),
    ]
    (bonus,) = [lot for lot in replay_lots(load_ledger(world.conn, as_of=date(2025, 7, 2))).open_lots]
    assert bonus.remaining_units == D(100)
    assert bonus.bonus_stripping_adjustment == D("5000")


def test_ex_date_after_record_date_is_refused() -> None:
    with pytest.raises(CorporateActionError) as exc:
        parse_draft(
            instrument_id=1,
            action_kind="BONUS",
            ex_date="2025-06-03",
            record_date="2025-06-01",
            ratio_num="1",
            ratio_den="1",
        )
    msg = str(exc.value).lower()
    assert "ex-date" in msg and "record date" in msg


def test_two_credit_rows_link_to_one_bonus_action(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-01", "100", "20000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "60")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "40")
    _action(world, inst)
    ledger = load_ledger(world.conn, as_of=date(2025, 6, 4))
    rep = replay_lots(ledger)
    (bonus,) = [lot for lot in rep.open_lots if lot.event_type == "BONUS"]
    assert bonus.remaining_units == D(100)
    assert len(rep.open_lots) == 2  # original 100 + one bonus 100, never 300
    assert sum((lot.remaining_units for lot in rep.open_lots), D(0)) == D(200)
    assert len(rep.matched_statement_bonus_credits) == 2
    assert not unlinked_statement_bonus_credits(ledger, rep, instrument_id=inst)


def test_credit_32_days_after_ex_date_without_allotment_links_once(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-01", "100", "20000")
    _action(world, inst, ex="2025-06-01", record="2025-06-01", allotment=None)
    _bonus_credit(world, world.acc_a, inst, "2025-07-03", "100")  # 32 days after ex-date
    ledger = load_ledger(world.conn, as_of=date(2025, 7, 4))
    rep = replay_lots(ledger)
    assert len(rep.matched_statement_bonus_credits) == 1
    lots = sorted(lot.remaining_units for lot in rep.open_lots)
    assert lots == [D(100), D(100)]  # original + one bonus, not two bonuses


def test_60_held_100_credited_1_1_gives_160_units_with_40_left_over(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-01", "60", "12000")
    credit_id = _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    _action(world, inst)
    ledger = load_ledger(world.conn, as_of=date(2025, 6, 4))
    rep = replay_lots(ledger)
    total = sum((lot.remaining_units for lot in rep.open_lots), D(0))
    assert total == D(160)
    assert rep.statement_bonus_credit_linked_units[credit_id] == D(60)
    assert rep.statement_bonus_credit_remaining_units[credit_id] == D(40)
    (left,) = unlinked_statement_bonus_credits(ledger, rep, instrument_id=inst)
    assert left.units == D(40)


def test_10_held_1_10_saved_2_credited_gives_12_units(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-01", "10", "1000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "2")
    _action(world, inst, num="1", den="10")
    ledger = load_ledger(world.conn, as_of=date(2025, 6, 4))
    rep = replay_lots(ledger)
    assert sum((lot.remaining_units for lot in rep.open_lots), D(0)) == D(12)
    assert [(lot.event_type, lot.remaining_units) for lot in rep.open_lots] == [
        ("BUY", D(10)),
        ("BONUS", D(1)),
        ("TRANSFER_IN", D(1)),
    ]


def test_statement_bonus_credits_never_count_as_transfer_in_for_stripping(world: World) -> None:
    inst = world.instrument()
    b_acc = world.account(PAN_A, "B2")
    world.buy(world.acc_a, inst, "2025-05-01", "100", "10000")
    world.buy(b_acc, inst, "2024-05-01", "50", "5000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    _bonus_credit(world, b_acc, inst, "2025-06-03", "50")
    _action(world, inst, ex="2025-06-01", record="2025-06-01", allotment="2025-06-03")
    # B gifts all its shares (50 original + 50 bonus) out, no money comes to A's accounts.
    world.event(
        b_acc,
        inst,
        "TRANSFER_OUT",
        "2025-06-20",
        "100",
        "0",
        detail={"narration": "Off-Market Transfer", "transfer_reason": "gift"},
    )
    world.sell(world.acc_a, inst, "2025-07-01", "100", "5000")  # loss 5,000
    ledger = load_ledger(world.conn, as_of=date(2025, 7, 2))
    rep = replay_lots(ledger)
    gain = realized_gains(ledger, "2025-26", PAN_A)
    (row,) = gain.rows
    assert row.gain == D("0.00") and row.bonus_stripping_loss_ignored == D("5000.00")
    assert row.bonus_stripping_unallocated_loss == D("0.00")
    (bonus,) = [lot for lot in rep.open_lots if lot.event_type == "BONUS"]
    assert bonus.account_id == world.acc_a
    assert bonus.remaining_cost == D("5000") and bonus.bonus_stripping_adjustment == D("5000")


def test_no_bonus_held_means_the_loss_is_not_stripped_even_with_statement_credits(world: World) -> None:
    inst = world.instrument()
    b_acc = world.account(PAN_A, "B2")
    world.buy(world.acc_a, inst, "2025-05-01", "100", "15000")
    world.buy(b_acc, inst, "2024-05-01", "50", "5000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    _bonus_credit(world, b_acc, inst, "2025-06-03", "50")
    _action(world, inst, ex="2025-06-01", record="2025-06-01", allotment="2025-06-03")
    world.event(
        b_acc,
        inst,
        "TRANSFER_OUT",
        "2025-06-20",
        "100",
        "0",
        detail={"narration": "Off-Market Transfer", "transfer_reason": "gift"},
    )
    world.buy(world.acc_a, inst, "2025-06-25", "10", "500")
    world.sell(world.acc_a, inst, "2025-07-01", "200", "10000")
    gains = _gains(world, date(2025, 7, 2))
    assert all(r.bonus_stripping_loss_ignored == D(0) for r in gains.rows)
    assert sum((r.gain for r in gains.rows), D(0)) == D("-5000.00")


def test_two_demats_gift_and_ignored_loss_goes_only_to_bonus_host(world: World) -> None:
    inst = world.instrument()
    b_acc = world.account(PAN_A, "B2")
    world.buy(world.acc_a, inst, "2025-05-01", "100", "20000")
    world.buy(b_acc, inst, "2024-05-01", "100", "20000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    _bonus_credit(world, b_acc, inst, "2025-06-03", "100")
    _action(world, inst, ex="2025-06-01", record="2025-06-01", allotment="2025-06-03")
    world.event(
        b_acc,
        inst,
        "TRANSFER_OUT",
        "2025-06-20",
        "200",
        "0",
        detail={"narration": "Off-Market Transfer", "transfer_reason": "gift"},
    )
    world.sell(world.acc_a, inst, "2025-07-01", "100", "10000")
    world.sell(world.acc_a, inst, "2025-08-01", "100", "12000")
    ledger = load_ledger(world.conn, as_of=date(2025, 8, 2))
    gains = realized_gains(ledger, "2025-26", PAN_A)
    assert [(r.sell_date, r.gain) for r in gains.rows] == [
        (date(2025, 7, 1), D("0.00")),
        (date(2025, 8, 1), D("2000.00")),
    ]
    assert all(r.bonus_stripping_unallocated_loss == D(0) for r in gains.rows)
    aug = next(r for r in gains.rows if r.sell_date == date(2025, 8, 1))
    assert aug.bonus_stripping_cost_adjustment == D("10000.00")
    assert gains.estimated_stcg_111a_tax == D("400.00")


def test_bonus_preview_reports_units_difference_and_never_says_count_twice(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-01", "60", "12000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    with world.client() as client:
        res = client.post(
            "/api/corporate-actions/preview",
            json={
                "instrument_id": inst,
                "action_kind": "BONUS",
                "ex_date": "2025-06-01",
                "record_date": "2025-06-01",
                "allotment_date": "2025-06-03",
                "ratio_num": "1",
                "ratio_den": "1",
            },
            headers={"Origin": "https://localhost"},
        )
        assert res.status_code == 200, res.text
        preview = res.json()
    text = " ".join(preview["warnings"])
    assert "may count it twice" not in text
    assert "60" in text and "100" in text and "statement" in text.lower()
    assert preview["units_before"] == preview["units_after"] == "160"


def test_prefill_ratio_is_per_account_small_whole_numbers(world: World) -> None:
    inst = world.instrument()
    other = world.account(PAN_A, "B2")
    world.buy(world.acc_a, inst, "2025-05-01", "15", "1500")
    world.buy(other, inst, "2025-05-01", "11", "1100")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "7")
    _bonus_credit(world, other, inst, "2025-06-03", "5")
    ledger = load_ledger(world.conn, as_of=date(2025, 6, 4))
    (prefill,) = statement_bonus_credit_prefills(ledger, instrument_id=inst)
    assert (prefill.ratio_num, prefill.ratio_den) == ("1", "2")
    assert prefill.allotment_date == date(2025, 6, 3)
    assert prefill.ex_date in (None, "")
    assert prefill.record_date is None
    _action(world, inst, ex="2025-06-01", record="2025-06-01", allotment="2025-06-03", num="1", den="2")
    ledger2 = load_ledger(world.conn, as_of=date(2025, 6, 4))
    rep = replay_lots(ledger2)
    by_acc = {}
    for lot in rep.open_lots:
        by_acc[lot.account_id] = by_acc.get(lot.account_id, D(0)) + lot.remaining_units
    assert by_acc == {world.acc_a: D(22), other: D(16)}


def _cas_model() -> CASData:
    return CASData(
        statement_period=StatementPeriod(**{"from": "01-Apr-2025", "to": "31-Mar-2026"}),
        investor_info=InvestorInfo(
            name="Aarav Sharma",
            email="aarav@example.com",
            address="Bengaluru",
            mobile="9999999999",
        ),
        cas_type=CASFileType.DETAILED,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio="12345678/90",
                amc="PPFAS Mutual Fund",
                name="Aarav Sharma",
                schemes=[
                    Scheme(
                        scheme="Parag Parikh Flexi Cap Fund - Direct Plan - Growth",
                        rta_code="PP001",
                        rta="CAMS",
                        isin="INF879O01027",
                        amfi="122639",
                        open=D("0"),
                        close=D("100"),
                        close_calculated=D("100"),
                        valuation=SchemeValuation(
                            date="31-Mar-2026",
                            nav=D("50"),
                            cost=D("10000"),
                            value=D("5000"),
                        ),
                        transactions=[
                            TransactionData(
                                date=date(2025, 5, 1),
                                description="Purchase",
                                amount=D("20000"),
                                units=D("100"),
                                nav=D("200"),
                                type=TransactionType.PURCHASE,
                            ),
                            TransactionData(
                                date=date(2025, 6, 3),
                                description="Bonus",
                                amount=D("0"),
                                units=D("100"),
                                nav=D("0"),
                                type=TransactionType.BONUS,
                            ),
                            TransactionData(
                                date=date(2025, 7, 1),
                                description="Redemption",
                                amount=D("-10000"),
                                units=D("-100"),
                                nav=D("100"),
                                type=TransactionType.REDEMPTION,
                            ),
                        ],
                    )
                ],
            )
        ],
    )


def test_mutual_fund_cas_bonus_is_a_statement_bonus_credit(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        raw = b"%PDF-1.4 made-up detailed cas with bonus"
        with patch(
            "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
            return_value=_cas_model(),
        ):
            prev = preview_import(w.conn, raw, "cas.pdf")
            commit_import(
                w.conn,
                w.cfg,
                prev,
                raw,
                pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
            )
        inst = int(w.conn.execute("SELECT id FROM instruments LIMIT 1").fetchone()[0])
        ledger = load_ledger(w.conn, as_of=date(2025, 7, 2))
        rep = replay_lots(ledger)
        credit = next(lot for lot in rep.open_lots if lot.statement_bonus_credit_id is not None)
        assert credit.remaining_units == D(100)
        gains = realized_gains(ledger, "2025-26", PAN)
        row = next(r for r in gains.rows if r.sell_date == date(2025, 7, 1))
        assert row.gain == D("-10000.00") and row.bonus_stripping_pending is True
        assert row.bonus_stripping_note and "not settled" in row.bonus_stripping_note
        (prefill,) = statement_bonus_credit_prefills(ledger, instrument_id=inst, pan=PAN)
        assert prefill.allotment_date == date(2025, 6, 3)
        assert prefill.ex_date in (None, "") and prefill.record_date is None
        assert (prefill.ratio_num, prefill.ratio_den) == ("1", "1")

        # Save 1:1 with the record date: units equal a hand-entered bonus (100 left, not 200).
        _action(w, inst, ex="2025-06-01", record="2025-06-01", allotment="2025-06-03")
        ledger2 = load_ledger(w.conn, as_of=date(2025, 7, 2))
        rep2 = replay_lots(ledger2)
        assert sum((lot.remaining_units for lot in rep2.open_lots), D(0)) == D(100)
        gains2 = realized_gains(ledger2, "2025-26", PAN)
        (row2,) = gains2.rows
        assert row2.gain == D("0.00") and row2.bonus_stripping_loss_ignored == D("10000.00")
        (bonus,) = rep2.open_lots
        assert bonus.bonus_stripping_adjustment == D("10000")
    finally:
        w.conn.close()


def test_bonus_in_a_company_name_is_not_a_bonus_credit() -> None:
    assert is_bonus_credit({"narration": "Shares of Bonus Ltd off market"}) is False
    assert is_bonus_credit({"narration": "Bonus Issue"}) is True
    assert is_bonus_credit({"narration": "BONUS_ISSUE"}) is True
    assert is_bonus_credit({"narration": "Corporate-Action Bonus_Issue"}) is True


def test_harvesting_agrees_on_credit_day_and_before_credit(world: World, monkeypatch) -> None:
    fixed = datetime(2025, 6, 3, 6, 0, tzinfo=UTC)
    monkeypatch.setattr("chavanni.core.clock.now_utc", lambda: fixed)
    # Existing short-term gain to offset so a loss option would otherwise be suggested.
    other = world.instrument("equity", "Gain Ltd", "INE000Z01044")
    world.buy(world.acc_a, other, "2025-04-01", "100", "1000")
    world.sell(world.acc_a, other, "2025-05-01", "100", "2000")
    inst = world.instrument("equity", "Cash Ltd", "INE000Z01045")
    world.buy(world.acc_a, inst, "2025-05-01", "100", "20000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    world.price(inst, "100", "2025-06-03")
    ledger = load_ledger(world.conn, as_of=date(2025, 6, 3))
    assert ledger.as_of == date(2025, 6, 3)
    rep = replay_lots(ledger)
    risk = tax_harvesting(ledger, "2025-26", PAN_A, replay=rep)
    assert not any(c.instrument_id == inst for c in risk.loss_suggestions)
    entry = next(e for e in risk.left_out if e.instrument_id == inst)
    msg = " ".join(r.message for r in entry.reasons)
    assert "credited by a statement" in msg or "bonus-stripping" in msg.lower()


def test_cas_bonus_lot_cost_source_is_nil(world: World) -> None:
    inst = world.instrument("mutual_fund", "Fund With Bonus", "INF000Z01077")
    world.event(
        world.acc_a,
        inst,
        "BUY",
        "2025-05-01",
        "100",
        "0",
        detail={"bonus_credit": True, "description": "Bonus"},
    )
    world.sell(world.acc_a, inst, "2025-07-01", "10", "500")
    gains = _gains(world, date(2025, 7, 2))
    (row,) = gains.rows
    assert row.cost_source == "nil"
    assert row.rule_evidence is not None


FUND_RANDOM_ISIN = "INF000Z01888"


def _random_fund_cas(
    purchase_day: str,
    purchase_units: Decimal,
    purchase_amount: Decimal,
    bonus_rows: list[tuple[date, Decimal]],
) -> CASData:
    close = purchase_units + sum((q for _d, q in bonus_rows), D(0))
    txns = [
        TransactionData(
            date=date.fromisoformat(purchase_day),
            description="Purchase",
            amount=purchase_amount,
            units=purchase_units,
            nav=(purchase_amount / purchase_units) if purchase_units else D(0),
            type=TransactionType.PURCHASE,
        )
    ]
    for day, units in bonus_rows:
        txns.append(
            TransactionData(
                date=day,
                description="Bonus",
                amount=D("0"),
                units=units,
                nav=D("0"),
                type=TransactionType.BONUS,
            )
        )
    return CASData(
        statement_period=StatementPeriod(**{"from": "01-Apr-2025", "to": "31-Mar-2026"}),
        investor_info=InvestorInfo(
            name="Aarav Sharma",
            email="aarav@example.com",
            address="Bengaluru",
            mobile="9999999999",
        ),
        cas_type=CASFileType.DETAILED,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio="12345678/90",
                amc="Random Mutual Fund",
                name="Aarav Sharma",
                schemes=[
                    Scheme(
                        scheme="Random Fund - Direct Plan - Growth",
                        rta_code="RND1",
                        rta="CAMS",
                        isin=FUND_RANDOM_ISIN,
                        amfi="999991",
                        open=D("0"),
                        close=close,
                        close_calculated=close,
                        valuation=SchemeValuation(
                            date="31-Mar-2026",
                            nav=D("10"),
                            cost=purchase_amount,
                            value=close * D("10"),
                        ),
                        transactions=txns,
                    )
                ],
            )
        ],
    )


def _import_random_fund_cas(w: World, seed: int, model: CASData) -> None:
    raw = f"%PDF-1.4 random fund cas {seed}".encode()
    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf",
        return_value=model,
    ):
        prev = preview_import(w.conn, raw, f"fund-{seed}.pdf")
        commit_import(
            w.conn,
            w.cfg,
            prev,
            raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        )


@pytest.mark.parametrize("seed", range(8))
def test_seeded_random_statement_credits_are_counted_by_independent_truth(
    tmp_path: Path, seed: int
) -> None:
    """Several demats and a fund CAS, rows, late credits, gifts, sales, save order (#125).

    The expected units, costs, ignored loss, adjustment and tax are calculated here by hand from
    the rules, not with the app's bonus-stripping or link helpers.
    """
    rng = random.Random(seed)
    complete = seed % 2 == 0
    save_first = (seed // 2) % 2 == 0
    num, den = rng.choice([(1, 1), (1, 2), (2, 1), (3, 2), (1, 3), (3, 1)])
    n_acc = rng.randint(2, 3)
    qtys = [rng.randint(120, 400) for _ in range(n_acc)]
    buy_price = D(rng.randint(100, 400))
    buy_day = date(2025, 5, 1)
    ex = date(2025, 6, 1)
    record = date(2025, 6, 1)
    allotment = rng.choice([ex, date(2025, 6, 5)])
    lag = rng.randint(2, 60)
    credit_day = max(ex, allotment) + timedelta(days=lag)
    second_lag = rng.randint(0, min(3, 60 - lag))
    second_day = credit_day + timedelta(days=second_lag)

    # Bonus action entitlement per demat account (whole shares, rounded down).
    effect = [(q * num) // den for q in qtys]
    statement_total: list[int] = []
    for i, eff in enumerate(effect):
        if complete:
            statement_total.append(eff)
        elif i == 0:
            statement_total.append(eff + rng.randint(1, max(2, eff // 5 + 3)))
        else:
            statement_total.append(eff)
    credit_rows: list[list[tuple[date, int]]] = []
    for _i, total in enumerate(statement_total):
        if rng.random() < 0.5 and total >= 2:
            k = rng.randint(1, total - 1)
            rows = [(credit_day, k)]
            if total - k > 0:
                rows.append((second_day, total - k))
        else:
            rows = [(credit_day, total)]
        credit_rows.append(rows)

    fund_qty = den * rng.randint(60, 110)
    fund_price = D(rng.randint(50, 200))
    fund_effect = (fund_qty * num) // den
    fund_statement = (
        fund_effect if complete else fund_effect + rng.randint(1, max(2, fund_effect // 5 + 3))
    )
    if rng.random() < 0.5 and fund_statement >= 2:
        fk = rng.randint(1, fund_statement - 1)
        fund_rows = [(credit_day, D(fk))]
        if fund_statement - fk > 0:
            fund_rows.append((second_day, D(fund_statement - fk)))
    else:
        fund_rows = [(credit_day, D(fund_statement))]

    if not complete:
        sale_before_qty = [rng.randint(1, q // 3) for q in qtys]
        sale_before_qty = [sale_before_qty[0], 0] + sale_before_qty[2:]
        sale_after_qty = [rng.randint(0, q // 3) for q in qtys]
        sale_after_qty = [sale_after_qty[0], 0] + sale_after_qty[2:]
        gift_qty = [0] * n_acc
        gift_qty[1] = rng.randint(1, qtys[1] // 3)
    else:
        sale_before_qty = [0] * n_acc
        sale_after_qty = [0] * n_acc
        gift_qty = [0] * n_acc

    w = World(tmp_path / f"random_{seed}")
    try:
        eq_inst = w.instrument("equity", "Random Equity Ltd", "INE000Z01999")
        fund_inst = w.instrument("mutual_fund", "Random Fund", FUND_RANDOM_ISIN)
        accounts = [w.acc_a] + [w.account(PAN_A, f"A{i + 2}") for i in range(1, n_acc)]

        def save_actions() -> None:
            _action(
                w,
                eq_inst,
                ex=ex.isoformat(),
                record=record.isoformat(),
                allotment=allotment.isoformat(),
                num=str(num),
                den=str(den),
            )
            _action(
                w,
                fund_inst,
                ex=ex.isoformat(),
                record=record.isoformat(),
                allotment=allotment.isoformat(),
                num=str(num),
                den=str(den),
            )

        if save_first:
            save_actions()
        for acc, qty in zip(accounts, qtys, strict=True):
            w.buy(acc, eq_inst, buy_day.isoformat(), str(qty), str(D(qty) * buy_price))
        for acc, rows in zip(accounts, credit_rows, strict=True):
            for day, units in rows:
                if units > 0:
                    _bonus_credit(w, acc, eq_inst, day.isoformat(), str(units))
        for acc, qty in zip(accounts, sale_before_qty, strict=True):
            if qty > 0:
                w.sell(acc, eq_inst, (credit_day - timedelta(days=1)).isoformat(), str(qty), str(D(qty) * buy_price))
        for acc, qty in zip(accounts, gift_qty, strict=True):
            if qty > 0:
                w.event(
                    acc,
                    eq_inst,
                    "TRANSFER_OUT",
                    (credit_day + timedelta(days=1)).isoformat(),
                    str(qty),
                    "0",
                    detail={"narration": "Off-Market Transfer", "transfer_reason": "gift"},
                )
        for acc, qty in zip(accounts, sale_after_qty, strict=True):
            if qty > 0:
                w.sell(acc, eq_inst, (credit_day + timedelta(days=2)).isoformat(), str(qty), str(D(qty) * buy_price))

        heavy = buy_price * D(5)
        if complete:
            total_original = sum(qtys)
            sale1_price = max(D(1), buy_price - rng.randint(1, max(1, int(buy_price) // 2)))
            sale1_day = credit_day + timedelta(days=1)
            sale2_day = credit_day + timedelta(days=2)
            for i, (acc, qty) in enumerate(zip(accounts, qtys, strict=True)):
                w.sell(acc, eq_inst, sale1_day.isoformat(), str(qty), str(D(qty) * sale1_price))
                if i < n_acc - 1:
                    w.sell(
                        acc,
                        eq_inst,
                        sale2_day.isoformat(),
                        str(effect[i]),
                        str(D(effect[i]) * heavy),
                    )

        _import_random_fund_cas(
            w,
            seed,
            _random_fund_cas(
                buy_day.isoformat(),
                D(fund_qty),
                D(fund_qty) * fund_price,
                fund_rows,
            ),
        )
        if not save_first:
            save_actions()

        as_of = credit_day + timedelta(days=5)
        ledger = load_ledger(w.conn, as_of=as_of)
        rep = replay_lots(ledger)
        gains = realized_gains(ledger, "2025-26", PAN_A)

        # Independent truth for final units, always (including missing purchases and leftovers).
        equity_out = [sale_before_qty[i] + sale_after_qty[i] + gift_qty[i] for i in range(n_acc)]
        expected_eq_total = sum(
            qtys[i] - equity_out[i] + max(effect[i], statement_total[i])
            for i in range(n_acc)
        )
        actual_eq_total = sum(
            (
                lot.remaining_units
                for lot in rep.open_lots
                if lot.instrument_id == eq_inst and lot.remaining_units > 0
            ),
            D(0),
        )
        if complete:
            # Sale 1 sold every original unit and sale 2 every account's bonus units but the last.
            expected_eq_total = effect[-1]
            assert actual_eq_total == D(expected_eq_total), seed
            assert rep.matched_statement_bonus_credits
        else:
            assert actual_eq_total == D(expected_eq_total), seed

        expected_fund_units = D(fund_qty) + D(max(fund_effect, fund_statement))
        actual_fund_units = sum(
            (
                lot.remaining_units
                for lot in rep.open_lots
                if lot.instrument_id == fund_inst and lot.remaining_units > 0
            ),
            D(0),
        )
        assert actual_fund_units == expected_fund_units, seed

        if complete:
            # Independent cost, ignored loss, adjustment and tax for the complete-files case.
            total_original = sum(qtys)
            loss = (buy_price - sale1_price) * total_original
            total_bonus = sum(effect)
            remaining_loss = loss
            adjustment: dict[int, Decimal] = {}
            ordered = sorted(accounts, key=lambda aid: ledger.accounts[aid].external_id)
            for idx, aid in enumerate(ordered):
                i = accounts.index(aid)
                if idx == len(ordered) - 1:
                    share = remaining_loss
                else:
                    share = (loss * D(effect[i]) / D(total_bonus)).quantize(
                        D("0.01"), rounding=ROUND_FLOOR
                    )
                adjustment[aid] = share
                remaining_loss -= share
            assert sum(adjustment.values(), D(0)) == loss

            bonus_lots = {
                lot.account_id: lot
                for lot in rep.open_lots
                if lot.instrument_id == eq_inst and lot.remaining_units > 0
            }
            last_aid = accounts[-1]
            assert set(bonus_lots) == {last_aid}
            last_lot = bonus_lots[last_aid]
            assert last_lot.remaining_units == D(effect[-1])
            assert last_lot.remaining_cost == adjustment[last_aid]
            assert last_lot.bonus_stripping_adjustment == adjustment[last_aid]

            sale1_rows = [r for r in gains.rows if r.sell_date == sale1_day]
            bonus_sale_rows = [r for r in gains.rows if r.sell_date == sale2_day]
            assert sale1_rows and all(r.gain == D("0.00") for r in sale1_rows)
            assert sum((r.bonus_stripping_loss_ignored for r in sale1_rows), D(0)) == loss
            assert len(bonus_sale_rows) == n_acc - 1
            total_gain = D(0)
            for i, aid in enumerate(accounts[:-1]):
                row = next(r for r in bonus_sale_rows if r.account_id == aid)
                expected_gain = (D(effect[i]) * heavy - adjustment[aid]).quantize(D("0.01"))
                assert row.units == D(effect[i])
                assert row.actual_cost == adjustment[aid]
                assert row.bonus_stripping_cost_adjustment == adjustment[aid]
                assert row.gain == expected_gain
                assert expected_gain > 0
                total_gain += expected_gain
            expected_tax = (total_gain * D("0.20")).quantize(D("0.01"))
            assert gains.estimated_stcg_111a_tax == expected_tax

            fund_lots = [
                lot for lot in rep.open_lots if lot.instrument_id == fund_inst and lot.remaining_units > 0
            ]
            assert sum((lot.remaining_units for lot in fund_lots), D(0)) == expected_fund_units
            purchase_lots = [
                lot for lot in fund_lots if lot.event_type == "BUY" and lot.remaining_cost > 0
            ]
            bonus_lots_f = [lot for lot in fund_lots if lot.remaining_cost == 0]
            assert len(purchase_lots) == 1 and purchase_lots[0].remaining_cost == D(fund_qty) * fund_price
            assert len(bonus_lots_f) == 1 and bonus_lots_f[0].remaining_units == D(fund_effect)
    finally:
        w.conn.close()


def test_future_credit_linked_to_saved_bonus_does_not_warn_on_earlier_sale(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-02-01", "200", "40000")
    _action(world, inst, ex="2025-06-01", record="2025-06-01", allotment="2025-06-05")
    world.sell(world.acc_a, inst, "2025-05-15", "100", "10000")
    _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    ledger = load_ledger(world.conn, as_of=date(2025, 7, 2))
    rep = replay_lots(ledger)
    # The credit is fully explained by the saved bonus (100 units it credits to that account).
    assert len(rep.matched_statement_bonus_credits) == 1
    assert rep.statement_bonus_credit_remaining_units == {
        next(iter(rep.matched_statement_bonus_credits)): D(0)
    }
    gains = realized_gains(ledger, "2025-26", PAN_A)
    (row,) = gains.rows
    assert row.gain == D("-10000.00")
    assert row.bonus_stripping_pending is False
    assert row.bonus_stripping_note is None


def _split(w: World, inst: int, ex: str, num: str, den: str) -> None:
    with write_tx(w.conn):
        w.conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, "
            "ratio_den, source, created_at) VALUES (?, 'SPLIT', ?, ?, ?, 'manual', '2026-01-01')",
            (inst, ex, num, den),
        )


@pytest.mark.parametrize(
    ("held", "split", "credits", "allotment", "units"),
    [
        ("100", ("2", "1"), [("2025-06-10", "200")], None, 400),
        ("100", ("2", "1"), [("2025-06-10", "200")], "2025-06-03", 400),
        ("100", ("2", "1"), [("2025-06-03", "60"), ("2025-06-10", "80")], None, 400),
        ("100", ("2", "1"), [("2025-06-03", "60"), ("2025-06-10", "90")], None, 410),
        ("90", ("1", "3"), [("2025-06-10", "30")], None, 60),
        ("90", ("10", "3"), [("2025-06-03", "50"), ("2025-06-10", "133")], None, 600),
    ],
)
def test_a_split_between_the_ex_date_and_the_credit_counts_units_once(
    world: World, held: str, split: tuple, credits: list, allotment: str | None, units: int
) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-10", held, "20000")
    _action(world, inst, allotment=allotment)
    _split(world, inst, "2025-06-05", *split)
    for on, qty in credits:
        _bonus_credit(world, world.acc_a, inst, on, qty)
    rep = replay_lots(load_ledger(world.conn, as_of=date(2025, 7, 1)))
    assert sum(lot.remaining_units for lot in rep.open_lots) == units
    notes = statement_bonus_difference_notes(load_ledger(world.conn, as_of=date(2025, 7, 1)), rep)
    assert bool(notes) == (units == 410)


@pytest.mark.parametrize("event_type", ["BUY", "TRANSFER_IN"])
def test_a_cost_the_user_enters_on_a_bonus_row_is_used(world: World, event_type: str) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-10", "100", "20000")
    credit = _bonus_credit(world, world.acc_a, inst, "2025-06-03", "100")
    # A 1:10 bonus saved shortly before must not take the purchase as its credit either.
    _action(world, inst, ex="2025-05-20", record="2025-05-20", allotment="2025-05-22", den="10")
    edit_event(
        world.conn, credit, event_type=event_type, price="150", amount="15000"
    )
    rep = replay_lots(load_ledger(world.conn, as_of=date(2025, 7, 1)))
    assert sum(lot.remaining_units for lot in rep.open_lots) == 210
    assert sum(lot.remaining_cost for lot in rep.open_lots) == 35000
    assert not unlinked_statement_bonus_credits(load_ledger(world.conn, as_of=date(2025, 7, 1)))


@pytest.mark.parametrize(
    ("narration", "bonus"),
    [
        ("Bonus (1:1)", True),
        ("BONUS CR", True),
        ("Bonus Equity Shares", True),
        ("Bonus: 1:1", True),
        ("CA/Bonus/123", True),
        ("CA - Listed Bonus", True),
        ("Bonus-INE040A01034", True),
        ("BONUS HDFC BANK LTD", True),
        ("BONUS Corporate Action", True),
        ("Corporate-Action Bonus_Issue", True),
        ("Off market transfer Bonus Shares Ltd", False),
        ("Transfer - Bonus Stock Broking", False),
        ("Shares of Bonus Ltd off market", False),
        ("Bonus Limited", False),
        ("Market Purchase Bonus Foods", False),
        ("Off Market Credit", False),
    ],
)
def test_bonus_narrations(narration: str, bonus: bool) -> None:
    assert is_bonus_credit({"narration": narration}) is bonus


def test_a_consolidation_between_two_credits_before_the_allotment_date(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-10", "100", "20000")
    _action(world, inst, allotment="2025-06-13")
    _split(world, inst, "2025-06-12", "1", "2")
    _bonus_credit(world, world.acc_a, inst, "2025-06-10", "60")
    _bonus_credit(world, world.acc_a, inst, "2025-06-13", "20")
    ledger = load_ledger(world.conn, as_of=date(2025, 7, 1))
    rep = replay_lots(ledger)
    assert sum(lot.remaining_units for lot in rep.open_lots) == 100
    assert statement_bonus_difference_notes(ledger, rep) == []


def _demat(w: World, ext: str, pan: str = PAN_A) -> int:
    acc = w.account(pan, ext)
    with write_tx(w.conn):
        w.conn.execute("UPDATE accounts SET institution = 'CDSL' WHERE id = ?", (acc,))
    return acc


def _pan_units(w: World, pan: str = PAN_A) -> Decimal:
    rep = replay_lots(load_ledger(w.conn, as_of=date(2025, 12, 1)))
    return sum((lot.remaining_units for lot in rep.open_lots if lot.owner_pan == pan), D("0"))


@pytest.mark.parametrize(
    ("own", "credits", "units", "note"),
    [
        ("0", ["100"], 200, None),
        ("0", ["60", "40"], 200, None),
        ("0", ["60"], 200, "statement credits 60"),
        ("0", ["110"], 210, "bonus gives 100"),
        ("30", ["130"], 260, None),
        ("30", ["30", "100"], 260, None),
    ],
)
def test_a_demat_credit_is_the_bonus_on_shares_bought_through_a_broker(
    world: World, own: str, credits: list[str], units: int, note: str | None
) -> None:
    inst = world.instrument()
    demat = _demat(world, "1208160011111111")
    world.buy(world.acc_a, inst, "2025-05-10", "100", "20000")
    if own != "0":
        world.event(demat, inst, "TRANSFER_IN", "2025-05-12", own, "0")
    _action(world, inst)
    for i, qty in enumerate(credits):
        _bonus_credit(world, demat, inst, f"2025-06-{3 + i:02d}", qty)
    assert _pan_units(world) == units
    ledger = load_ledger(world.conn, as_of=date(2025, 12, 1))
    notes = statement_bonus_difference_notes(ledger, replay_lots(ledger))
    assert (note is None and notes == []) or (len(notes) == 1 and note in notes[0])


def test_another_persons_broker_shares_do_not_explain_a_credit(world: World) -> None:
    inst = world.instrument()
    demat = _demat(world, "1208160011111111")
    world.buy(world.acc_b, inst, "2025-05-10", "100", "20000")
    _action(world, inst)
    _bonus_credit(world, demat, inst, "2025-06-03", "100")
    assert _pan_units(world) == 100
    assert _pan_units(world, "ABCDE1234F") == 200


def test_no_ratio_is_suggested_when_a_broker_also_holds_the_share(world: World) -> None:
    inst = world.instrument()
    demat = _demat(world, "1208160011111111")
    world.buy(world.acc_a, inst, "2025-01-10", "100", "20000")
    world.event(demat, inst, "TRANSFER_IN", "2025-01-12", "100", "0")
    _bonus_credit(world, demat, inst, "2025-06-03", "200")
    (prefill,) = statement_bonus_credit_prefills(load_ledger(world.conn, as_of=date(2025, 7, 1)))
    assert (prefill.ratio_num, prefill.ratio_den) == ("", "")


def test_random_broker_and_demat_histories_equal_the_bonus_entered_by_hand(tmp_path: Path) -> None:
    for seed in range(25):
        rng = random.Random(seed)
        hand, both = World(tmp_path / f"h{seed}"), World(tmp_path / f"s{seed}")
        brokers = rng.choice([1, 1, 2])
        rows: list[tuple[int, str, str, str, str]] = []
        for b in range(brokers):
            rows.append((b, "BUY", "2025-05-10", str(rng.randint(1, 60) * 10), "20000"))
            if rng.random() < 0.5:
                rows.append((b, "SELL", "2025-07-10", "10", "900"))
        num, den = rng.choice([("1", "1"), ("1", "2"), ("2", "1"), ("1", "5")])
        split = rng.choice([None, ("2", "1"), ("10", "1")])
        results = []
        for w in (hand, both):
            inst = w.instrument()
            accs = [w.acc_a, w.account(PAN_A, "A2")][:brokers]
            for b, kind, on, qty, amount in rows:
                w.event(accs[b], inst, kind, on, qty, amount)
            _action(w, inst, num=num, den=den)
            if split:
                _split(w, inst, "2025-06-05", *split)
            if w is both:
                bonus = sum(D(q) for _b, k, _on, q, _a in rows if k == "BUY") * D(num) / D(den)
                factor = D(split[0]) if split else D("1")
                part = (bonus / 2).to_integral_value(ROUND_FLOOR)
                demats = [_demat(w, "1208160011111111"), _demat(w, "1208160022222222")]
                _bonus_credit(w, demats[0], inst, "2025-06-03", str(part))
                _bonus_credit(w, rng.choice(demats), inst, "2025-06-10", str((bonus - part) * factor))
            gains = _gains(w, date(2025, 12, 1))
            results.append((_pan_units(w), [(r.gain, r.units) for r in gains.rows]))
            w.conn.close()
        assert results[0] == results[1], seed


# --- Statements that already count an unrecorded split or bonus ------------------------------

_SPLIT_DAY = date(2025, 6, 16)
_AS_OF = date(2026, 12, 10)


def _listed_split(
    w: World, purpose: str = "FV SPLT FRM RS 10 TO RS 5", day: str = "2025-06-16"
) -> None:
    with write_tx(w.conn):
        w.conn.execute(
            "INSERT INTO corporate_action_feed (source, exchange, trade_date, ex_date, symbol, "
            "isin, raw_purpose, event_category, source_file, source_url, fetched_at) "
            "VALUES ('nse_pr_bc', 'NSE', ?, ?, 'ALPHA', 'INE000A01011', ?, "
            "'split', 'f', 'u', '2026-01-01')",
            (day, day, purpose),
        )


def _split_holding(w: World, bought: str = "10") -> int:
    """Shares bought at 200 before a listed 2:1 split, with closes of 200 then and 100 now."""
    inst = w.instrument()
    if bought != "0":
        w.buy(w.acc_a, inst, "2025-01-08", bought, str(200 * int(bought)))
    w.price(inst, "200", "2025-06-13")
    w.price(inst, "100", "2026-12-09")
    _listed_split(w)
    return inst


def _balance(w: World, acc: int, inst: int, on: str, qty: str) -> None:
    w.event(
        acc,
        inst,
        "OPENING_LOT",
        on,
        qty,
        "0",
        detail={
            "demat_opening_balance": True,
            "opening_balance_only": True,
            "cost_known": False,
            "acquired_known": False,
        },
    )


def _value(w: World, inst: int, as_of: date = _AS_OF) -> tuple[Decimal, Decimal | None, bool]:
    """Units, value, and whether the split is still asked for."""
    ledger = load_ledger(w.conn, as_of=as_of)
    holding = next(h for h in compute_holdings(ledger) if h.instrument_id == inst)
    codes = {r.code for r in holding_quality(ledger, holding).reasons}
    return holding.units, holding.market_value, "unrecorded_us_split" in codes


def test_a_holding_known_only_from_later_statements_needs_no_split(world: World) -> None:
    inst = _split_holding(world, "0")
    _balance(world, world.acc_a, inst, "2025-09-30", "20")
    assert _value(world, inst) == (20, 2000, False)


@pytest.mark.parametrize("arrives_as", ["balance", "credit"])
def test_a_statement_that_brings_the_units_to_the_split_ratio_counts_it(
    world: World, arrives_as: str
) -> None:
    inst = _split_holding(world)
    if arrives_as == "balance":
        _balance(world, world.acc_a, inst, "2025-09-30", "20")
    else:
        _bonus_credit(world, world.acc_a, inst, "2025-06-18", "10", narration="Corporate Action")
    assert _value(world, inst) == (20, 2000, False)
    # Before that statement the units are still counted the old way.
    assert _value(world, inst, date(2025, 6, 17)) == (10, 2000, True)


def test_a_balance_bought_more_units_since_still_counts_the_split(world: World) -> None:
    inst = _split_holding(world)
    world.buy(world.acc_a, inst, "2025-08-01", "5", "500")
    _balance(world, world.acc_a, inst, "2025-09-30", "25")
    assert _value(world, inst) == (25, 2500, False)


def test_a_later_balance_counts_the_split_though_a_purchase_was_never_imported(
    world: World,
) -> None:
    inst = _split_holding(world)
    # 20 after the split, and 3 more that no imported file has.
    _balance(world, world.acc_a, inst, "2025-09-30", "23")
    assert _value(world, inst) == (23, 2300, False)


def test_a_balance_days_after_the_split_must_match_its_ratio(world: World) -> None:
    inst = _split_holding(world)
    # New shares take days to be credited, so 12 may still be the old count.
    _balance(world, world.acc_a, inst, "2025-06-18", "12")
    assert _value(world, inst)[1:] == (None, True)


def test_a_credit_to_the_linked_demat_counts_a_brokers_shares(world: World) -> None:
    demat = world.account(PAN_A, "D1", "CDSL")
    broker = world.account(PAN_A, "BRK1", "Zerodha")
    with write_tx(world.conn):
        world.conn.execute("UPDATE accounts SET kind = 'broker' WHERE id = ?", (broker,))
        world.conn.execute(
            "INSERT INTO account_links (account_id, target_kind, holds_in_account_id, created_at) "
            "VALUES (?, 'demat', ?, '2026-01-01')",
            (broker, demat),
        )
    inst = _split_holding(world, "0")
    world.buy(broker, inst, "2025-01-08", "10", "2000")
    _bonus_credit(world, demat, inst, "2025-06-18", "10", narration="Corporate Action")
    assert _value(world, inst) == (20, 2000, False)


@pytest.mark.parametrize("arrives_as", ["balance", "credit"])
@pytest.mark.parametrize("demats", [1, 2])
def test_a_statement_counts_the_shares_of_brokers_whose_demat_is_not_known(
    world: World, arrives_as: str, demats: int
) -> None:
    first = [world.account(PAN_A, f"D{n}", "CDSL") for n in range(demats)][0]
    brokers = [world.account(PAN_A, f"BRK{n}", "Zerodha") for n in range(2)]
    with write_tx(world.conn):
        world.conn.executemany(
            "UPDATE accounts SET kind = 'broker' WHERE id = ?", [(b,) for b in brokers]
        )
    inst = _split_holding(world, "0")
    world.buy(brokers[0], inst, "2025-01-08", "10", "2000")
    if arrives_as == "balance":
        _balance(world, first, inst, "2025-09-30", "20")
    else:
        _bonus_credit(world, first, inst, "2025-06-18", "10", narration="Corporate Action")
    assert _value(world, inst) == (20, 2000, False)


@pytest.mark.parametrize(
    ("event_type", "moved", "units"), [("TRANSFER_IN", "5", 25), ("TRANSFER_OUT", "4", 16)]
)
def test_a_credit_counts_the_split_whatever_moved_in_the_demat_before_it(
    world: World, event_type: str, moved: str, units: int
) -> None:
    inst = _split_holding(world, "0")
    _balance(world, world.acc_a, inst, "2025-03-31", "10")
    world.event(
        world.acc_a,
        inst,
        event_type,
        "2025-06-17",
        moved,
        "0",
        detail={"cdsl_depository_txn": True, "narration": "Market trade"},
    )
    _bonus_credit(world, world.acc_a, inst, "2025-06-18", "10", narration="Corporate Action")
    assert _value(world, inst) == (units, units * 100, False)


@pytest.mark.parametrize("arrives_as", ["balance", "credit"])
def test_units_a_statement_adds_for_the_split_are_not_money_put_in(
    world: World, arrives_as: str
) -> None:
    inst = _split_holding(world)
    world.price(inst, "100", "2025-06-16")
    if arrives_as == "balance":
        _balance(world, world.acc_a, inst, "2025-09-30", "20")
    else:
        _bonus_credit(world, world.acc_a, inst, "2025-06-18", "10", narration="Corporate Action")
    ledger = load_ledger(world.conn, as_of=_AS_OF)
    series = twr_and_series(ledger, start=date(2025, 1, 8), end=_AS_OF)
    assert series.twr_pct == 0
    assert {p.portfolio_value for p in series.points} == {D("2000")}


def test_only_units_beyond_the_split_are_money_put_in(world: World) -> None:
    inst = _split_holding(world)
    world.price(inst, "100", "2025-06-16")
    # 20 after the split, and 5 more that no imported file has.
    _balance(world, world.acc_a, inst, "2025-09-30", "25")
    ledger = load_ledger(world.conn, as_of=_AS_OF)
    series = twr_and_series(ledger, start=date(2025, 1, 8), end=_AS_OF)
    assert series.twr_pct == 0
    assert series.points[-1].portfolio_value == 2500


def test_a_credit_that_does_not_match_the_ratio_explains_nothing(world: World) -> None:
    inst = _split_holding(world)
    _bonus_credit(world, world.acc_a, inst, "2025-06-18", "1", narration="Corporate Action")
    # 10 units held before and 1 of unknown count: no one price fits them.
    units, value, asked = _value(world, inst)
    assert (units, value, asked) == (11, None, True)


def test_an_unchanged_balance_long_after_the_split_is_in_the_new_count(world: World) -> None:
    inst = world.instrument()
    world.price(inst, "200", "2025-06-13")
    world.price(inst, "100", "2026-12-09")
    _listed_split(world)
    # Entered in today's count: 20 units, though bought before the split.
    world.buy(world.acc_a, inst, "2025-01-08", "20", "2000")
    _balance(world, world.acc_a, inst, "2025-12-31", "20")
    assert _value(world, inst) == (20, 2000, False)


def test_trades_entered_in_the_new_count_use_divided_older_closes(world: World) -> None:
    inst = world.instrument()
    world.price(inst, "200", "2025-01-08")
    world.price(inst, "200", "2025-06-13")
    world.price(inst, "100", "2026-12-09")
    _listed_split(world)
    world.buy(world.acc_a, inst, "2025-01-08", "20", "2000")  # at 100, half that day's close
    assert _value(world, inst) == (20, 2000, False)
    # Days before the split too: the close of then is per old share.
    ledger = load_ledger(world.conn, as_of=_AS_OF)
    series = twr_and_series(ledger, start=date(2025, 1, 8), end=_AS_OF)
    assert {p.portfolio_value for p in series.points} == {D("2000")}
    # Someone else's 10 at the price of the day are still counted the old way.
    world.buy(world.acc_b, inst, "2025-01-08", "10", "2000")
    ledger = load_ledger(world.conn, as_of=_AS_OF)
    values = {
        pan: compute_holdings(ledger, pan=pan)[0].market_value for pan in (PAN_A, "ABCDE1234F")
    }
    assert values == {PAN_A: D("2000"), "ABCDE1234F": D("2000")}


def test_harvesting_prices_each_account_by_its_own_count(world: World) -> None:
    inst = _split_holding(world, "0")
    world.buy(world.acc_a, inst, "2025-01-08", "10", "1000")
    world.buy(world.acc_b, inst, "2025-09-01", "20", "1000")
    ledger = load_ledger(world.conn, as_of=_AS_OF)
    reports = [tax_harvesting(ledger, "2026-27", pan) for pan in (PAN_A, "ABCDE1234F")]
    prices = {
        row.account_id: row.price
        for report in reports
        for row in (*report.gain_suggestions, *report.loss_suggestions)
    }
    assert prices == {world.acc_a: D("200"), world.acc_b: D("100")}
    warned = {
        row.account_id: "split_not_recorded" in {w.code for w in row.warnings}
        for report in reports
        for row in (*report.gain_suggestions, *report.loss_suggestions)
    }
    assert warned == {world.acc_a: True, world.acc_b: False}


@pytest.mark.parametrize(("cost", "listed"), [("4000", 0), ("8000", 1)])
def test_a_lot_nearing_long_term_is_priced_by_its_accounts_count(
    world: World, cost: str, listed: int
) -> None:
    inst = world.instrument()
    world.price(inst, "300", "2026-06-12")
    world.price(inst, "150", "2026-12-09")
    _split(world, inst, "2026-02-02", "2", "1")
    _listed_split(world, day="2026-06-16")
    # 20 after the recorded split, at 200 or 400 each. The term depends on a gain or loss, judged
    # at the 300 that fits this account and not at the 150 that fits the other.
    world.buy(world.acc_a, inst, "2025-12-20", "10", cost)
    world.buy(world.acc_b, inst, "2026-09-01", "20", "3000")
    ledger = load_ledger(world.conn, as_of=_AS_OF)
    assert len(has_approaching_ltcg_lot(ledger)) == listed
