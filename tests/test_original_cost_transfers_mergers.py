"""Original cost and dates through own-account transfers and fund mergers (issue #24).

All PANs, names and statements here are made up. Every figure is worked out by hand from
docs/tax-rules.md#corporate-actions-and-transfers.
"""

from __future__ import annotations

import random
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core import clock
from chavanni.core.analytics.returns import portfolio_cashflows, twr_and_series
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import (
    load_ledger,
    match_fund_mergers,
    match_own_transfers,
    replay_lots,
)
from chavanni.core.ledger.models import (
    Account,
    CorporateAction,
    Instrument,
    Ledger,
    LedgerEvent,
    PanInfo,
    SchemeClassRow,
)
from chavanni.core.tax.gains import realized_gains

PAN = "QQQQQ1111Q"  # allow-listed made-up sample PAN
PAN2 = "WWWWW1234W"
D = Decimal
FY = "2025-26"
ORIGIN = {"Origin": "https://localhost"}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _d(s: str) -> date:
    return date.fromisoformat(s)


class LedgerBook:
    """A small in-memory Ledger builder for pure replay tests."""

    def __init__(self, pan: str = PAN, as_of: str = "2026-12-01") -> None:
        self.as_of = _d(as_of)
        self.pans = {pan: PanInfo(pan=pan, label="Test Person", is_primary=True, pan_id="p1")}
        self.accounts: dict[int, Account] = {}
        self.instruments: dict[int, Instrument] = {}
        self.events: list[LedgerEvent] = []
        self.actions: dict[int, list[CorporateAction]] = defaultdict(list)
        self.scheme_classes: dict[int, list[SchemeClassRow]] = defaultdict(list)
        self.nav_2018: dict[int, Decimal] = {}
        self._next_acc = 1
        self._next_inst = 1
        self._next_ev = 1
        self._next_ca = 1
        self.pan = pan

    def account(self, ext: str, pan: str | None = None, kind: str = "demat") -> int:
        aid = self._next_acc
        self._next_acc += 1
        self.accounts[aid] = Account(
            id=aid,
            kind=kind,
            institution="TestBroker",
            external_id=ext,
            owner_pan=pan if pan is not None else self.pan,
            holding_pattern="single",
            owner_confirmed_at=None,
            status="active",
            superseded_by=None,
        )
        return aid

    def instrument(
        self,
        kind: str = "equity",
        name: str = "Test Ltd",
        isin: str | None = None,
        *,
        basis: str = "equity_oriented",
    ) -> int:
        iid = self._next_inst
        self._next_inst += 1
        self.instruments[iid] = Instrument(
            id=iid,
            kind=kind,
            isin=isin or f"INE000T{self._next_inst:05d}",
            amfi_code=None,
            ticker=None,
            exchange=None,
            name=name,
            amc=None,
            category=None,
            sub_category=None,
            plan_type=None,
            option_type=None,
            sector=None,
            market_cap=None,
            ter=None,
            currency="INR",
            metadata={},
        )
        self.scheme_classes[iid].append(
            SchemeClassRow(
                instrument_id=iid,
                effective_from=_d("1990-01-01"),
                effective_to=None,
                basis=basis,
                source="user",
            )
        )
        return iid

    def event(
        self,
        etype: str,
        day: str,
        qty: str,
        amount: str,
        *,
        acc: int,
        inst: int,
        fees: str = "0",
        price: str = "0",
        detail: dict | None = None,
        source: str = "manual",
    ) -> int:
        eid = self._next_ev
        self._next_ev += 1
        self.events.append(
            LedgerEvent(
                id=eid,
                event_type=etype,
                account_id=acc,
                instrument_id=inst,
                trade_date=_d(day),
                settle_date=None,
                quantity=D(qty),
                price=D(price),
                amount=D(amount),
                fees=D(fees),
                currency="INR",
                related_event_id=None,
                source_kind=source,
                import_file_id=None,
                dedup_key=f"k{eid}",
                occurrence_index=0,
                detail=detail or {},
            )
        )
        return eid

    def action(self, inst: int, kind: str, ex: str, num: str, den: str, **detail) -> None:
        self.actions[inst].append(
            CorporateAction(
                id=self._next_ca,
                instrument_id=inst,
                action_kind=kind,
                ex_date=_d(ex),
                record_date=_d(ex),
                ratio_num=D(num),
                ratio_den=D(den),
                detail=detail,
                source="manual",
            )
        )
        self._next_ca += 1

    def ledger(self) -> Ledger:
        return Ledger(
            as_of=self.as_of,
            pans=dict(self.pans),
            accounts=dict(self.accounts),
            instruments=dict(self.instruments),
            events=list(self.events),
            corporate_actions=dict(self.actions),
            prices_by_inst={},
            scheme_classes=dict(self.scheme_classes),
            nav_2018=dict(self.nav_2018),
            snapshots=[],
            mf_holdings={},
            import_latest_dates={},
        )


def _sell_all_rows(ledger: Ledger, fy: str, pan: str = PAN):
    rep = realized_gains(ledger, fy, pan)
    return rep


# --------------------------------------------------------------------------------------
# Own-account transfers


@pytest.mark.parametrize(
    ("out_day", "in_day"),
    [("2025-06-10", "2025-06-10"), ("2025-06-10", "2025-06-08"), ("2025-06-10", "2025-06-12")],
    ids=["same-day", "incoming-before-outgoing", "incoming-after-outgoing"],
)
def test_partial_transfer_across_several_lots_matches_the_same_history_in_one_account(
    out_day: str, in_day: str
) -> None:
    b = LedgerBook()
    a1 = b.account("A1")
    a2 = b.account("A2")
    inst = b.instrument()
    # Lot 1: 100 @ 100 (cost 10,000 + fees 50), held over a year before sale -> LTCG.
    b.event("BUY", "2023-05-10", "100", "10000", acc=a1, inst=inst, fees="50", price="100")
    # Lot 2: 60 @ 200 (cost 12,000 + fees 30), bought 2025-02-20 -> STCG on 2025-07-01.
    b.event("BUY", "2025-02-20", "60", "12000", acc=a1, inst=inst, fees="30", price="200")
    # Transfer 130 (all of lot 1 + 30 of lot 2) to A2 in parts of the lot queue.
    b.event("TRANSFER_OUT", out_day, "130", "0", acc=a1, inst=inst)
    b.event("TRANSFER_IN", in_day, "130", "45000", acc=a2, inst=inst)
    # Sell the 130 from A2 for 300 each = 39,000.
    b.event("SELL", "2025-07-01", "130", "39000", acc=a2, inst=inst, price="300")
    # Sell the remaining 30 from A1 for 300 each = 9,000.
    b.event("SELL", "2025-07-02", "30", "9000", acc=a1, inst=inst, price="300")
    ledger = b.ledger()
    matches = match_own_transfers(ledger)
    assert matches.out_to_in and matches.in_to_out
    rep = _sell_all_rows(ledger, FY)
    by_sale = defaultdict(list)
    for row in rep.rows:
        by_sale[(row.sell_date, row.units)].append(row)
    # A2 130: 100 lot1 -> sale 30,000, cost 10,000 + 50 fee = 10,050, gain 19,950 LTCG.
    #           30 lot2 -> sale 9,000, cost 6,000 + 15 fee = 6,015, gain 2,985 STCG.
    rows_a2 = [r for r in rep.rows if r.sell_date == _d("2025-07-01")]
    assert len(rows_a2) == 2
    long_row = next(r for r in rows_a2 if r.acq_date == _d("2023-05-10"))
    short_row = next(r for r in rows_a2 if r.acq_date == _d("2025-02-20"))
    assert (long_row.units, long_row.actual_cost, long_row.gain, long_row.term) == (
        D(100),
        D("10050.00"),
        D("19950.00"),
        "LTCG",
    )
    assert (short_row.units, short_row.actual_cost, short_row.gain, short_row.term) == (
        D(30),
        D("6015.00"),
        D("2985.00"),
        "STCG",
    )
    # A1's sale of the remaining 30 of lot 2 has the left-over cost and fee of that lot.
    rows_a1 = [r for r in rep.rows if r.sell_date == _d("2025-07-02")]
    assert len(rows_a1) == 1
    remain = rows_a1[0]
    assert remain.acq_date == _d("2025-02-20")
    assert remain.units == D(30)
    assert remain.actual_cost == D("6015.00")
    assert remain.gain == D("2985.00") and remain.term == "STCG"
    # The same history kept in one account gives the same figures (A2 + A1 full sale).
    total_gain = sum((r.gain for r in rep.rows), D(0))
    total_cost = sum((r.actual_cost for r in rep.rows), D(0))
    # 39,000 + 9,000 - (10,050 + 6,015 + 6,015) = 48,000 - 22,080 = 25,920.
    assert total_cost == D("22080.00")
    assert total_gain == D("25920.00")


def test_two_transfers_on_one_day_and_a_tie_is_no_match() -> None:
    b = LedgerBook()
    a1 = b.account("A1")
    a2 = b.account("A2")
    inst = b.instrument()
    b.event("BUY", "2024-01-01", "100", "10000", acc=a1, inst=inst)
    # Two distinct transfers on the same day match by their units.
    b.event("TRANSFER_OUT", "2025-06-10", "20", "0", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2025-06-10", "20", "0", acc=a2, inst=inst)
    b.event("TRANSFER_OUT", "2025-06-10", "40", "0", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2025-06-10", "40", "0", acc=a2, inst=inst)
    ledger = b.ledger()
    matches = match_own_transfers(ledger)
    assert len(matches.out_to_in) == 2
    lots = replay_lots(ledger).open_lots
    assert sorted(
        (aid, sum((lot.remaining_units for lot in lots if lot.account_id == aid), D(0)))
        for aid in {a1, a2}
    ) == [(a1, D(40)), (a2, D(60))]
    # Two identical pairs on one day are ambiguous: a tie is no match at all.
    tie = LedgerBook()
    t1 = tie.account("A1")
    t2 = tie.account("A2")
    ti = tie.instrument()
    tie.event("BUY", "2024-04-01", "100", "10000", acc=t1, inst=ti)
    for _ in range(2):
        tie.event("TRANSFER_OUT", "2025-06-10", "20", "0", acc=t1, inst=ti)
        tie.event("TRANSFER_IN", "2025-06-10", "20", "5000", acc=t2, inst=ti)
    tl = tie.ledger()
    tm = match_own_transfers(tl)
    assert tm.out_to_in == {} and tm.in_to_out == {}
    lots = replay_lots(tl).open_lots
    # Unmatched outgoing closes 40 FIFO; unmatched incoming creates 40 with unknown cost/date.
    dest_lots = [lot for lot in lots if lot.account_id == t2]
    assert len(dest_lots) == 2
    assert all(not lot.cost_known and not lot.acquired_known for lot in dest_lots)
    src_lots = [lot for lot in lots if lot.account_id == t1]
    assert sum((lot.remaining_units for lot in src_lots), D(0)) == D(60)


def test_one_side_imported_and_another_person_is_not_matched() -> None:
    b = LedgerBook()
    a1 = b.account("A1")
    a2 = b.account("A2")
    inst = b.instrument()
    b.event("BUY", "2024-01-01", "10", "1000", acc=a1, inst=inst)
    # Incoming only, with a statement amount and date: unknown cost and date (#13).
    b.event("TRANSFER_IN", "2025-06-10", "4", "4000", acc=a2, inst=inst)
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in == {}
    lots = {lot.account_id: lot for lot in replay_lots(ledger).open_lots}
    assert (lots[a2].remaining_units, lots[a2].cost_known, lots[a2].acquired_known) == (
        D(4),
        False,
        False,
    )
    assert lots[a2].remaining_cost == D("4000")
    # Outgoing only: FIFO leaves the account, non-taxable, no lot at the other end.
    c = LedgerBook()
    c1 = c.account("A1")
    ci = c.instrument()
    c.event("BUY", "2024-01-01", "10", "1000", acc=c1, inst=ci)
    c.event("TRANSFER_OUT", "2025-06-10", "4", "0", acc=c1, inst=ci)
    cl = c.ledger()
    assert match_own_transfers(cl).out_to_in == {}
    clots = replay_lots(cl).open_lots
    assert len(clots) == 1 and clots[0].account_id == c1 and clots[0].remaining_units == D(6)
    assert realized_gains(cl, FY, PAN).rows == []
    # Same units/date but a different PAN is another person's transfer: no match.
    d = LedgerBook()
    d1 = d.account("A1", PAN)
    d2 = d.account("A2", PAN2)
    di = d.instrument()
    d.event("BUY", "2024-01-01", "10", "1000", acc=d1, inst=di)
    d.event("TRANSFER_OUT", "2025-06-10", "4", "0", acc=d1, inst=di)
    d.event("TRANSFER_IN", "2025-06-10", "4", "2500", acc=d2, inst=di)
    dl = d.ledger()
    assert match_own_transfers(dl).out_to_in == {}
    dlots = {lot.account_id: lot for lot in replay_lots(dl).open_lots}
    assert not dlots[d2].cost_known and not dlots[d2].acquired_known
    # Dates more than the strict window apart are not matched either.
    f = LedgerBook()
    f1 = f.account("A1")
    f2 = f.account("A2")
    fi = f.instrument()
    f.event("BUY", "2024-01-01", "10", "1000", acc=f1, inst=fi)
    f.event("TRANSFER_OUT", "2025-06-01", "4", "0", acc=f1, inst=fi)
    f.event("TRANSFER_IN", "2025-06-12", "4", "2500", acc=f2, inst=fi)
    fl = f.ledger()
    assert match_own_transfers(fl).out_to_in == {}
    flots = {lot.account_id: lot for lot in replay_lots(fl).open_lots}
    assert not flots[f2].cost_known


def test_transfer_preserves_sgb_primary_and_split_date_and_grandfathering_facts() -> None:
    # SGB subscribed at issue and moved in part to a second account keeps the primary exemption.
    b = LedgerBook()
    a1 = b.account("A1")
    a2 = b.account("A2")
    sgb = b.instrument("sgb", "SGB 2020", isin="IN0020200011", basis="other")
    b.event("SGB_ISSUE", "2020-09-08", "10", "31100", acc=a1, inst=sgb, price="3110")
    b.event("TRANSFER_OUT", "2025-06-10", "4", "0", acc=a1, inst=sgb)
    b.event("TRANSFER_IN", "2025-06-10", "4", "5000", acc=a2, inst=sgb)
    moved_lots = {lot.account_id: lot for lot in replay_lots(b.ledger()).open_lots}
    assert moved_lots[a2].is_sgb_primary and moved_lots[a2].event_type == "SGB_ISSUE"
    assert moved_lots[a1].remaining_units == D(6)
    b.event("REDEMPTION", "2026-10-01", "4", "20000", acc=a2, inst=sgb, price="5000")
    rep = realized_gains(b.ledger(), "2026-27", PAN)
    (row,) = rep.rows
    assert row.term == "EXEMPT" and row.section == "EXEMPT"
    # Split lot facts and 31-Jan-2018 value follow the moved lot.
    s = LedgerBook()
    x1 = s.account("A1")
    x2 = s.account("A2")
    eq = s.instrument(isin="INE000T00001")
    s.nav_2018[eq] = D("600")
    s.event("BUY", "2016-06-01", "100", "10000", acc=x1, inst=eq, price="100")
    s.action(eq, "SPLIT", "2017-03-01", "2", "1")
    s.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=x1, inst=eq)
    s.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=x2, inst=eq)
    s.event("SELL", "2025-09-01", "100", "90000", acc=x2, inst=eq, price="900")
    rep2 = realized_gains(s.ledger(), FY, PAN)
    (row2,) = rep2.rows
    # 100 post-split shares cost 10,000; 31 Jan 2018 FMV 600 x 100 = 60,000; gain 90,000 - 60,000.
    assert row2.acq_date == _d("2016-06-01")
    assert row2.grandfathered and row2.fmv_2018_total == D("60000.00")
    assert row2.gain == D("30000.00") and row2.term == "LTCG"


# --------------------------------------------------------------------------------------
# Fund mergers


def test_fund_merger_carries_lots_at_the_ratio_with_cost_and_date_kept_and_fmv_carried() -> None:
    b = LedgerBook()
    acc = b.account("Z1")
    old = b.instrument("mutual_fund", "Old Fund", isin="INF000Z01001", basis="equity_oriented")
    new = b.instrument("mutual_fund", "New Fund", isin="INF000Z01002", basis="equity_oriented")
    # Old Fund has a 31-Jan-2018 NAV of 100 per unit; New Fund has none of its own.
    b.nav_2018[old] = D("100")
    # Lot 1 pre-2018: 10 units cost 500 + fees 5, acquired 2017-01-01.
    b.event("BUY", "2017-01-01", "10", "500", acc=acc, inst=old, fees="5", price="50")
    # Lot 2 post-2018: 5 units cost 2000, acquired 2024-01-01.
    b.event("BUY", "2024-01-01", "5", "2000", acc=acc, inst=old, price="400")
    # Merger 2025-06-15: 15 old units -> 30 new units (1 : 2).
    b.event("TRANSFER_OUT", "2025-06-15", "15", "0", acc=acc, inst=old, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "30", "0", acc=acc, inst=new)
    ledger = b.ledger()
    matches = match_fund_mergers(ledger)
    assert len(matches.out_to_in) == 1
    rep_lots = replay_lots(ledger)
    new_lots = [lot for lot in rep_lots.open_lots if lot.instrument_id == new]
    assert len(new_lots) == 2
    l1 = next(lot for lot in new_lots if lot.acq_date == _d("2017-01-01"))
    l2 = next(lot for lot in new_lots if lot.acq_date == _d("2024-01-01"))
    assert (l1.remaining_units, l1.remaining_cost, l1.remaining_fees) == (
        D(20),
        D("500"),
        D("5"),
    )
    assert (l2.remaining_units, l2.remaining_cost, l2.remaining_fees) == (
        D(10),
        D("2000"),
        D("0"),
    )
    assert l1.fmv_2018_carried and l1.fmv_2018_per_unit == D("50")
    # Total cost unchanged: 500 + 5 + 2000 = 2505.
    assert sum((lot.cost_with_fees for lot in new_lots), D(0)) == D("2505")
    # Sell all 30 new units on 2025-07-01 for 5000. Lot 1's 20 units keep the 2017 date and
    # 31-Jan-2018 value: old FMV 100 x 10 = 1000 spread over 20 new units = 50 each -> 1000 total.
    b.event("SELL", "2025-07-01", "30", "5000", acc=acc, inst=new, price="166.6667")
    rep = realized_gains(b.ledger(), FY, PAN)
    rows = [r for r in rep.rows if r.instrument_id == new]
    assert len(rows) == 2
    pre = next(r for r in rows if r.acq_date == _d("2017-01-01"))
    post = next(r for r in rows if r.acq_date == _d("2024-01-01"))
    # Sale allocated: 20/30 * 5000 = 3333.33 for pre, 10/30 * 5000 = 1666.67 for post.
    assert pre.grandfathered and pre.fmv_2018_total == D("1000.00")
    assert pre.cost_of_acquisition == D("1000.00")
    assert pre.gain == D("2333.33") and pre.term == "LTCG"
    assert pre.holding_from == _d("2017-01-01")
    assert not post.grandfathered and post.actual_cost == D("2000.00")
    assert post.gain == D("-333.33") and post.term == "LTCG"
    # Old scheme has no open lots left.
    assert not [lot for lot in replay_lots(b.ledger()).open_lots if lot.instrument_id == old]


def test_carried_merger_fmv_and_date_follow_a_later_own_account_transfer() -> None:
    b = LedgerBook()
    z1 = b.account("Z1")
    z2 = b.account("Z2")
    old = b.instrument("mutual_fund", "Old Fund", isin="INF000Z01011", basis="equity_oriented")
    new = b.instrument("mutual_fund", "New Fund", isin="INF000Z01012", basis="equity_oriented")
    b.nav_2018[old] = D("100")
    b.event("BUY", "2017-01-01", "10", "500", acc=z1, inst=old, price="50")
    b.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=z1, inst=old, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "20", "0", acc=z1, inst=new)
    # Move the merged units to a second account: carried 2018 FMV (50 per new unit) and date go too.
    b.event("TRANSFER_OUT", "2025-07-01", "20", "0", acc=z1, inst=new)
    b.event("TRANSFER_IN", "2025-07-01", "20", "9000", acc=z2, inst=new)
    b.event("SELL", "2025-09-01", "20", "5000", acc=z2, inst=new, price="250")
    rep = realized_gains(b.ledger(), FY, PAN)
    (row,) = rep.rows
    assert row.account_label.endswith("Z2")
    assert row.acq_date == _d("2017-01-01")
    assert row.grandfathered and row.fmv_2018_total == D("1000.00")
    assert row.cost_of_acquisition == D("1000.00")
    assert row.gain == D("4000.00") and row.term == "LTCG"


def test_unlinked_merger_rows_stay_unknown_and_do_not_restart_cost_or_date() -> None:
    b = LedgerBook()
    acc = b.account("Z1")
    old = b.instrument("mutual_fund", "Old Fund", isin="INF000Z01001")
    new = b.instrument("mutual_fund", "New Fund", isin="INF000Z01002")
    b.event("BUY", "2017-01-01", "10", "500", acc=acc, inst=old, price="50")
    # Incoming merger with no outgoing row: unknown, even with a statement amount and date.
    b.event("SWITCH_IN_MERGER", "2025-06-15", "20", "9000", acc=acc, inst=new)
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in == {}
    lot = next(lot for lot in replay_lots(ledger).open_lots if lot.instrument_id == new)
    assert not lot.cost_known and not lot.acquired_known
    assert next(lot for lot in replay_lots(ledger).open_lots if lot.instrument_id == old).remaining_units == D(10)
    # A merger pair too far apart or with the same scheme is no match.
    c = LedgerBook()
    acc2 = c.account("Z1")
    old2 = c.instrument("mutual_fund", "Old", isin="INF000Z01003")
    new2 = c.instrument("mutual_fund", "New", isin="INF000Z01004")
    c.event("BUY", "2018-01-01", "10", "500", acc=acc2, inst=old2)
    c.event("TRANSFER_OUT", "2025-06-01", "10", "0", acc=acc2, inst=old2, detail={"merger": True})
    c.event("SWITCH_IN_MERGER", "2025-06-20", "20", "9000", acc=acc2, inst=new2)
    assert match_fund_mergers(c.ledger()).out_to_in == {}


# --------------------------------------------------------------------------------------
# Bonus stripping and transfers


def test_bonus_stripping_tracks_bonus_units_moved_by_a_matched_transfer() -> None:
    b = LedgerBook()
    a1 = b.account("A1")
    a2 = b.account("A2")
    inst = b.instrument("mutual_fund", "Bonus Fund", isin="INF000Z02001")
    b.event("BUY", "2025-05-10", "100", "20000", acc=a1, inst=inst, price="200")
    b.action(inst, "BONUS", "2025-06-01", "1", "1")
    # Move both original and bonus units (200) to A2 on 2025-06-10.
    b.event("TRANSFER_OUT", "2025-06-10", "200", "0", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2025-06-10", "200", "0", acc=a2, inst=inst)
    ledger = b.ledger()
    assert len(match_own_transfers(ledger).out_to_in) == 1
    # Sell the 100 original units on 2025-07-10 for 10,000: loss 10,000 ignored and added to the
    # 100 bonus units, which are now (moved) in A2 and fully tracked.
    b.event("SELL", "2025-07-10", "100", "10000", acc=a2, inst=inst, price="100")
    ledger2 = b.ledger()
    rep = realized_gains(ledger2, FY, PAN)
    (row,) = rep.rows
    assert row.gain == D("0.00")
    assert row.bonus_stripping_loss_ignored == D("10000.00")
    assert row.bonus_stripping_unallocated_loss == D("0.00")
    assert "not added to any lot" not in (row.rule_note or "").lower()
    bonus = [lot for lot in replay_lots(ledger2).open_lots if lot.event_type == "BONUS"]
    assert len(bonus) == 1 and bonus[0].account_id == a2
    assert bonus[0].remaining_cost == D("10000") and bonus[0].bonus_stripping_adjustment == D("10000")
    assert bonus[0].bonus_stripping_note and "10,000" in bonus[0].bonus_stripping_note
    # Move that adjusted bonus lot to a third account and sell it: the adjustment and note move too.
    a3 = b.account("A3")
    b.event("TRANSFER_OUT", "2025-08-01", "100", "0", acc=a2, inst=inst)
    b.event("TRANSFER_IN", "2025-08-01", "100", "0", acc=a3, inst=inst)
    ledger3 = b.ledger()
    moved_bonus = [lot for lot in replay_lots(ledger3).open_lots if lot.event_type == "BONUS"]
    assert len(moved_bonus) == 1 and moved_bonus[0].account_id == a3
    assert moved_bonus[0].remaining_cost == D("10000")
    assert moved_bonus[0].bonus_stripping_adjustment == D("10000")
    assert moved_bonus[0].bonus_stripping_note
    b.event("SELL", "2025-09-01", "100", "15000", acc=a3, inst=inst, price="150")
    rep2 = realized_gains(b.ledger(), FY, PAN)
    row2 = next(r for r in rep2.rows if r.sell_date == _d("2025-09-01"))
    assert row2.actual_cost == D("10000.00")
    assert row2.gain == D("5000.00")
    assert row2.bonus_stripping_cost_adjustment == D("10000.00")
    assert row2.rule_note and "bonus-stripping" in row2.rule_note.lower()


# --------------------------------------------------------------------------------------
# Returns and statement balances


def test_matched_transfer_is_not_a_cashflow_at_person_or_family_level_and_moves_account_lots() -> None:
    b = LedgerBook()
    a1 = b.account("A1")
    a2 = b.account("A2")
    inst = b.instrument("equity", "Test Share", isin="INE000T00002")
    b.event("BUY", "2020-01-01", "100", "10000", acc=a1, inst=inst, price="100")
    b.event("TRANSFER_OUT", "2021-01-01", "100", "15000", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2021-01-01", "100", "15000", acc=a2, inst=inst)
    # Price 100 on every sample date -> flat 0% return; no fake inflow/outflow on transfer date.
    from chavanni.core.ledger.models import PricePoint

    b_ledger = b.ledger()
    b_ledger.prices_by_inst[inst] = [
        PricePoint(inst, _d("2020-01-01"), "nse_bhavcopy", D("100"), None, "INR"),
        PricePoint(inst, _d("2022-01-01"), "nse_bhavcopy", D("100"), None, "INR"),
    ]
    b_ledger.as_of = _d("2022-01-01")
    ledger = b_ledger
    for pan_scope in (PAN, None):
        cfs = portfolio_cashflows(ledger, pan=pan_scope, current_value=D("10000"))
        assert not any(d == _d("2021-01-01") for d, _amt in cfs), cfs
        # Buy 10,000 in; terminal 10,000 -> flat, not counted as 15,000 in + 15,000 out.
        assert cfs == [(_d("2020-01-01"), D("-10000")), (_d("2022-01-01"), D("10000"))]
    twr = twr_and_series(ledger, _d("2020-02-01"), _d("2022-01-01"), pan=PAN)
    assert twr.twr_pct == D("0.0")
    # Account-level effect: all 100 units and the 10,000 cost moved from A1 to A2.
    lots = replay_lots(ledger).open_lots
    assert len(lots) == 1
    assert lots[0].account_id == a2 and lots[0].remaining_units == D(100)
    assert lots[0].remaining_cost == D("10000") and lots[0].acq_date == _d("2020-01-01")


def test_statement_balance_destination_sees_lots_moved_by_transfer(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2019-01-01')",
            (PAN,),
        )
        a1 = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('demat', 'TestBroker', 'A1', ?, '2019-01-01')",
                (PAN,),
            ).lastrowid
        )
        a2 = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('demat', 'TestBroker', 'A2', ?, '2019-01-01')",
                (PAN,),
            ).lastrowid
        )
        inst = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES ('equity', 'INE000T00003', 'Test Ltd')"
            ).lastrowid
        )

        def add(etype: str, acc: int, day: str, qty: str, amount: str, detail: dict | None = None) -> None:
            import json

            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, "
                "price, amount, fees, source_kind, dedup_key, created_at, detail) "
                "VALUES (?, ?, ?, ?, ?, '0', ?, '0', 'manual', ?, '2026-01-01', ?)",
                (etype, acc, inst, day, qty, amount, f"{etype}-{day}-{qty}-{acc}", json.dumps(detail or {})),
            )

        add("BUY", a1, "2024-01-01", "100", "10000")
        add("TRANSFER_OUT", a1, "2025-01-10", "100", "0")
        add("TRANSFER_IN", a2, "2025-01-10", "100", "15000")
        # The destination statement's opening balance says 100 units on 2025-02-01: the moved lot
        # already explains all 100, so nothing is added and its original cost is not lost.
        add(
            "OPENING_LOT",
            a2,
            "2025-02-01",
            "100",
            "15000",
            detail={"opening_balance_only": True, "demat_opening_balance": True},
        )
    ledger = load_ledger(conn)
    lots = replay_lots(ledger).open_lots
    assert len(lots) == 1
    assert lots[0].account_id == a2 and lots[0].remaining_units == D(100)
    assert lots[0].cost_known and lots[0].remaining_cost == D("10000")
    opening = next(ev for ev in ledger.events if ev.event_type == "OPENING_LOT")
    assert opening.quantity == D(0) and opening.statement_explained == D(100)
    conn.close()


# --------------------------------------------------------------------------------------
# Seeded random history: two accounts with transfers in parts equal one account


def _build_random_history(seed: int, two_accounts: bool) -> tuple[Ledger, str]:
    rng = random.Random(seed)
    b = LedgerBook(as_of="2026-06-30")
    a1 = b.account("A1")
    a2 = b.account("A2") if two_accounts else a1
    inst = b.instrument("equity", "Random Ltd", isin=f"INE000T{seed:05d}")
    # 2-4 buys, whole units, between 2019 and 2024.
    lots: list[tuple[date, int, str, str]] = []
    for _i in range(rng.randint(2, 4)):
        year = rng.randint(2019, 2024)
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        qty = rng.choice([20, 30, 40, 50, 60, 80, 100])
        price = rng.choice([50, 100, 150, 200, 250, 300])
        fees = rng.choice([0, 5, 10, 25, 40])
        amount = qty * price
        when = date(year, month, day)
        lots.append((when, qty, str(amount), str(fees)))
    for when, qty, amount, fees in sorted(lots):
        b.event("BUY", when.isoformat(), str(qty), amount, acc=a1, inst=inst, fees=fees, price=str(Decimal(amount) / qty))
    # A split (whole-share multiple) and a 1:1 bonus: no fractions, same in both accounts.
    split_day = date(2024, 8, 15)
    bonus_day = date(2025, 2, 10)
    b.action(inst, "SPLIT", split_day.isoformat(), "2", "1")
    b.action(inst, "BONUS", bonus_day.isoformat(), "1", "1")
    # Choose a price whose total sale value divides exactly over whole shares: the test compares
    # paise-exact gains across accounts, where a lot may be split into two rows.
    total_units_at_sale = D(0)
    if two_accounts:
        total_units_at_sale = sum(
            (
                lot.remaining_units
                for lot in replay_lots(b.ledger()).open_lots
            ),
            D(0),
        )
    else:
        total_units_at_sale = sum(
            (lot.remaining_units for lot in replay_lots(b.ledger()).open_lots), D(0)
        )
    price_factor = rng.choice([1, 2, 3, 4])
    sale_price = total_units_at_sale * price_factor if total_units_at_sale > 0 else D(100)
    if two_accounts:
        # Transfer parts of the FIFO queue from A1 to A2 on distinct dates, some before and some
        # after the split/bonus; incoming is dated a day before or after the outgoing row.
        transfer_dates = sorted(
            {
                date(2024, 6, 1),
                date(2024, 11, 1),
                date(2025, 4, 1),
                date(2025, 5, 1),
            }
        )
        for td in transfer_dates:
            current = [
                lot
                for lot in replay_lots(b.ledger(), as_of=td).open_lots
                if lot.account_id == a1
            ]
            total = sum((lot.remaining_units for lot in current), D(0))
            if total <= D(2):
                continue
            # A fifth to a half of the account, always a whole number >= 1.
            max_qty = int(total) - 1
            if max_qty < 1:
                continue
            qty = rng.randint(1, max(1, max_qty // 2))
            shift = rng.choice([-1, 0, 1])
            in_day = date.fromordinal(td.toordinal() + shift)
            b.event("TRANSFER_OUT", td.isoformat(), str(qty), "0", acc=a1, inst=inst)
            b.event("TRANSFER_IN", in_day.isoformat(), str(qty), "0", acc=a2, inst=inst)
    # Sell everything in each account on one day at one price (same total proceeds in both worlds).
    sale_day = "2026-01-15"
    if two_accounts:
        for aid in (a1, a2):
            units = sum(
                (lot.remaining_units for lot in replay_lots(b.ledger()).open_lots if lot.account_id == aid),
                D(0),
            )
            if units > 0:
                b.event("SELL", sale_day, str(units), str(units * sale_price), acc=aid, inst=inst, price=str(sale_price))
    else:
        units = sum((lot.remaining_units for lot in replay_lots(b.ledger()).open_lots), D(0))
        b.event("SELL", sale_day, str(units), str(units * sale_price), acc=a1, inst=inst, price=str(sale_price))
    return b.ledger(), "2025-26"


@pytest.mark.parametrize("seed", range(1, 26))
def test_random_transfers_match_the_same_history_in_one_account(seed: int) -> None:
    two, fy = _build_random_history(seed, two_accounts=True)
    one, _ = _build_random_history(seed, two_accounts=False)
    rep_two = realized_gains(two, fy, PAN)
    rep_one = realized_gains(one, fy, PAN)
    assert len(rep_two.rows) > 0

    def summary(rep):
        by_term: dict[str, list[Decimal]] = defaultdict(lambda: [D(0), D(0), D(0)])
        for r in rep.rows:
            slot = by_term[r.term]
            slot[0] += r.units
            slot[1] += r.gain
            slot[2] += r.actual_cost
        return (
            sum((r.units for r in rep.rows), D(0)),
            sum((r.gain for r in rep.rows), D(0)),
            sum((r.actual_cost for r in rep.rows), D(0)),
            {k: tuple(v) for k, v in sorted(by_term.items())},
        )

    assert summary(rep_two) == summary(rep_one)
    # No lot is left open in either, and no transfer became a taxable sale.
    assert not replay_lots(two).open_lots
    assert not replay_lots(one).open_lots


def test_import_order_and_undo_of_a_matched_transfer_stay_consistent(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    header = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"

    def import_row(
        account: str, etype: str, day: str, qty: str, amount: str, price: str = "0"
    ) -> int:
        raw = (
            header
            + f"{account},{PAN},equity,INE000T09991,TESTCO,Test Co Ltd,{etype},{day},{qty},{price},{amount},0\n"
        ).encode()
        prev = preview_import(conn, raw, f"{account}-{etype}.csv")
        res = commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        )
        return res.import_file_id

    buy = import_row("A1", "BUY", "2024-01-01", "100", "10000", "100")
    # Import the incoming row FIRST: with no outgoing row it is unknown cost/date.
    incoming = import_row("A2", "TRANSFER_IN", "2025-06-10", "100", "15000", "150")
    ledger = load_ledger(conn)
    lots = replay_lots(ledger).open_lots
    a2_lot = next(lot for lot in lots if ledger.accounts[lot.account_id].external_id == "A2")
    assert not a2_lot.cost_known and not a2_lot.acquired_known
    # Then import the outgoing row: the replay matches them and moves the original known lot.
    outgoing = import_row("A1", "TRANSFER_OUT", "2025-06-10", "100", "0")
    ledger = load_ledger(conn)
    lots = replay_lots(ledger).open_lots
    assert len(lots) == 1
    moved = lots[0]
    assert ledger.accounts[moved.account_id].external_id == "A2"
    assert moved.cost_known and moved.acquired_known
    assert moved.remaining_cost == D("10000") and moved.acq_date == _d("2024-01-01")
    # Undo the outgoing row: the incoming row is unmatched again and unknown; undo incoming too.
    reverse_import(conn, outgoing)
    ledger = load_ledger(conn)
    lots = replay_lots(ledger).open_lots
    a2_lot = next(lot for lot in lots if ledger.accounts[lot.account_id].external_id == "A2")
    assert not a2_lot.cost_known and not a2_lot.acquired_known
    reverse_import(conn, incoming)
    lots = replay_lots(load_ledger(conn)).open_lots
    assert len(lots) == 1
    assert load_ledger(conn).accounts[lots[0].account_id].external_id == "A1"
    assert lots[0].remaining_units == D(100) and lots[0].remaining_cost == D("10000")
    assert reverse_import(conn, buy).reversed_events == 1
    assert replay_lots(load_ledger(conn)).open_lots == []
    conn.close()
