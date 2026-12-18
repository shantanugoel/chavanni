"""Tax-harvesting suggestions from the app's own calculation with an in-memory sale (issue #27).

All PANs, names, statements and prices are made up. Every expected figure is worked out in the
test from the recorded ledger, not copied from the implementation.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.models import (
    ZERO,
    Account,
    CorporateAction,
    Instrument,
    Ledger,
    LedgerEvent,
    PanInfo,
    PricePoint,
    SchemeClassRow,
)
from chavanni.core.seed_demo import seed_demo_data
from chavanni.core.tax.gains import realized_gains, tax_harvesting
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

D = Decimal
PAN = "AAAPZ5454Q"
PAN2 = "BBBBB2222B"
FY = "2026-27"
AS_OF = date(2026, 12, 15)


class Book:
    """A small direct Ledger builder for harvesting edge cases."""

    def __init__(self, *, as_of: date = AS_OF) -> None:
        self.as_of = as_of
        self.accounts: dict[int, Account] = {}
        self.instruments: dict[int, Instrument] = {}
        self.events: list[LedgerEvent] = []
        self.actions: dict[int, list[CorporateAction]] = defaultdict(list)
        self.prices: dict[int, list[PricePoint]] = defaultdict(list)
        self.classes: dict[int, list[SchemeClassRow]] = defaultdict(list)
        self._acc = 0
        self._inst = 0
        self._ev = 0
        self._isn = 0
        self._ca = 0

    def account(self, label: str = "TestBroker · A1", *, kind: str = "demat", pan: str = PAN) -> int:
        self._acc += 1
        self.accounts[self._acc] = Account(
            id=self._acc,
            kind=kind,
            institution=label.split(" · ")[0],
            external_id=label.split(" · ")[-1],
            owner_pan=pan,
            holding_pattern="single",
            owner_confirmed_at=None,
            status="active",
            superseded_by=None,
        )
        return self._acc

    def instrument(
        self,
        name: str,
        *,
        kind: str = "equity",
        isin: str | None = None,
        ticker: str | None = None,
        category: str | None = None,
        sub_category: str | None = None,
        scheme: str | None = None,
    ) -> int:
        self._inst += 1
        iid = self._inst
        if isin is None:
            self._isn += 1
            prefix = "INF" if kind in ("mutual_fund", "etf") else "INE"
            isin = f"{prefix}000T{self._isn:05d}"
        self.instruments[iid] = Instrument(
            id=iid,
            kind=kind,
            isin=isin,
            amfi_code=None,
            ticker=ticker,
            exchange="NSE" if kind in ("equity", "etf", "sgb") else None,
            name=name,
            amc=None,
            category=category,
            sub_category=sub_category,
            plan_type=None,
            option_type=None,
            sector=None,
            market_cap=None,
            ter=None,
            currency="INR",
            metadata={},
        )
        if scheme is not None:
            self.classes[iid].append(
                SchemeClassRow(
                    instrument_id=iid,
                    effective_from=date(1990, 1, 1),
                    effective_to=None,
                    basis=scheme,
                    source="user",
                )
            )
        return iid

    def event(
        self,
        account: int,
        instrument: int,
        etype: str,
        day: date | str,
        qty: str | Decimal,
        amount: str | Decimal,
        *,
        fees: str | Decimal = "0",
        detail: dict | None = None,
    ) -> int:
        if isinstance(day, str):
            day = date.fromisoformat(day)
        q = D(str(qty))
        a = D(str(amount))
        f = D(str(fees))
        self._ev += 1
        self.events.append(
            LedgerEvent(
                id=self._ev,
                event_type=etype,
                account_id=account,
                instrument_id=instrument,
                trade_date=day,
                settle_date=None,
                quantity=q,
                price=(a / q) if q else ZERO,
                amount=a,
                fees=f,
                currency="INR",
                related_event_id=None,
                source_kind="manual",
                import_file_id=None,
                dedup_key=f"e{self._ev}",
                occurrence_index=0,
                detail=dict(detail or {}),
            )
        )
        return self._ev

    def buy(self, account: int, instrument: int, day: date | str, qty: str, amount: str, **kw) -> int:
        return self.event(account, instrument, "BUY", day, qty, amount, **kw)

    def sell(self, account: int, instrument: int, day: date | str, qty: str, amount: str, **kw) -> int:
        return self.event(account, instrument, "SELL", day, qty, amount, **kw)

    def price(self, instrument: int, day: date | str, value: str, *, source: str = "manual") -> None:
        if isinstance(day, str):
            day = date.fromisoformat(day)
        self.prices[instrument].append(
            PricePoint(
                instrument_id=instrument,
                as_of=day,
                source=source,
                price=D(value),
                prev_close=None,
                currency="INR",
            )
        )

    def bonus(
        self,
        instrument: int,
        ex_date: date | str,
        *,
        ratio_num: str = "1",
        ratio_den: str = "1",
        record_date: date | str | None = None,
        allotment_date: date | str | None = None,
    ) -> None:
        if isinstance(ex_date, str):
            ex_date = date.fromisoformat(ex_date)
        if isinstance(record_date, str):
            record_date = date.fromisoformat(record_date)
        if isinstance(allotment_date, str):
            allotment_date = date.fromisoformat(allotment_date)
        self._ca += 1
        self.actions[instrument].append(
            CorporateAction(
                id=self._ca,
                instrument_id=instrument,
                action_kind="BONUS",
                ex_date=ex_date,
                record_date=record_date,
                ratio_num=D(ratio_num),
                ratio_den=D(ratio_den),
                detail={},
                source="test",
                allotment_date=allotment_date,
            )
        )

    def ledger(self, *, as_of: date | None = None) -> Ledger:
        when = as_of or self.as_of
        return Ledger(
            as_of=when,
            pans={PAN: PanInfo(pan=PAN, label="Test One", is_primary=True)},
            accounts=dict(self.accounts),
            instruments=dict(self.instruments),
            events=sorted(self.events, key=lambda e: (e.trade_date, e.id)),
            corporate_actions={k: sorted(v, key=lambda a: (a.ex_date, a.id)) for k, v in self.actions.items()},
            prices_by_inst={k: sorted(v, key=lambda p: p.as_of) for k, v in self.prices.items()},
            scheme_classes=dict(self.classes),
            nav_2018={},
            snapshots=[],
            mf_holdings={},
            import_latest_dates={},
            memo={},
            settlement_remainders={},
        )


def _record(ledger: Ledger, suggestion, *, event_id: int | None = None) -> tuple[Ledger, int]:
    ev_id = event_id or max((e.id for e in ledger.events), default=0) + 1
    ev = LedgerEvent(
        id=ev_id,
        event_type="SELL",
        account_id=suggestion.account_id,
        instrument_id=suggestion.instrument_id,
        trade_date=suggestion.sale_date,
        settle_date=None,
        quantity=suggestion.units,
        price=suggestion.price,
        amount=suggestion.sale_amount,
        fees=ZERO,
        currency="INR",
        related_event_id=None,
        source_kind="manual",
        import_file_id=None,
        dedup_key=f"recorded-{ev_id}",
        occurrence_index=0,
        detail={},
    )
    return replace(ledger, events=[*ledger.events, ev], memo={}), ev_id


def _recorded_gain(ledger: Ledger, suggestion, pan: str = PAN, fy: str = FY) -> tuple[Decimal, Decimal, Decimal]:
    draft, ev_id = _record(ledger, suggestion)
    rep = replay_lots(draft, as_of=ledger.as_of)
    gains = realized_gains(draft, fy, pan, replay=rep)
    rows = [r for r in gains.rows if r.sell_event_id == ev_id]
    assert sum((r.units for r in rows), ZERO) == suggestion.units
    short = sum((r.gain for r in rows if r.term == "STCG"), ZERO)
    long = sum((r.gain for r in rows if r.term == "LTCG"), ZERO)
    return short, long, short + long


def _assert_recorded_matches(ledger: Ledger, suggestion, pan: str = PAN, fy: str = FY) -> None:
    short, long, total = _recorded_gain(ledger, suggestion, pan, fy)
    assert (short, long, total) == (
        suggestion.short_term_gain,
        suggestion.long_term_gain,
        suggestion.total_gain,
    ), suggestion


def _record_all(ledger: Ledger, suggestions: list, pan: str = PAN) -> list[int]:
    events = list(ledger.events)
    next_id = max((e.id for e in events), default=0) + 1
    ids = []
    for s in suggestions:
        events.append(
            LedgerEvent(
                id=next_id,
                event_type="SELL",
                account_id=s.account_id,
                instrument_id=s.instrument_id,
                trade_date=s.sale_date,
                settle_date=None,
                quantity=s.units,
                price=s.price,
                amount=s.sale_amount,
                fees=ZERO,
                currency="INR",
                related_event_id=None,
                source_kind="manual",
                import_file_id=None,
                dedup_key=f"recorded-{next_id}",
                occurrence_index=0,
                detail={},
            )
        )
        ids.append(next_id)
        next_id += 1
    draft = replace(ledger, events=events, memo={})
    return ids, draft


# --- ONE suggestion per account and instrument, FIFO total, hits and misses ----------------------


def test_reliance_like_old_loss_and_bonus_gain_is_one_net_gain_not_a_loss():
    b = Book()
    acc = b.account()
    reliance = b.instrument("Test Reliance-like Ltd", kind="equity")
    b.buy(acc, reliance, "2024-05-11", "700", "1694000", fees="847")
    b.bonus(reliance, "2024-10-28")
    b.price(reliance, "2026-12-15", "1295")
    ledger = b.ledger()

    report = tax_harvesting(ledger, FY, PAN)
    assert report.loss_suggestions == []
    (s,) = report.gain_suggestions
    assert s.instrument_id == reliance and s.account_id == acc
    # All 1,400 units (700 bought + 700 bonus) in FIFO order; the total is a gain, not the old
    # lot's loss. One suggestion for the account and instrument.
    assert s.units == D("1400")
    assert s.short_term_gain == D("0.00")
    assert s.long_term_gain == s.total_gain and s.total_gain > ZERO
    assert report.ltcg_112a_headroom >= s.total_gain
    _assert_recorded_matches(ledger, s)


def test_oldest_lot_gain_and_newer_lot_loss_uses_the_total_sale_result():
    b = Book()
    acc = b.account()
    inst = b.instrument("Test Mixed Lots Ltd")
    b.buy(acc, inst, "2022-01-10", "100", "100000")  # 1,000 each, long-term
    b.buy(acc, inst, "2025-01-10", "100", "200000")  # 2,000 each, long-term by Dec 2026
    b.price(inst, "2026-12-15", "1600")
    ledger = b.ledger()

    report = tax_harvesting(ledger, FY, PAN)
    (s,) = report.gain_suggestions
    assert s.units == D("200")
    # 100 x 600 gain + 100 x (1,600 - 2,000) loss = 20,000 net gain, not a loss on the newer lot.
    assert (s.short_term_gain, s.long_term_gain, s.total_gain) == (
        D("0.00"),
        D("20000.00"),
        D("20000.00"),
    )
    assert report.loss_suggestions == []
    _assert_recorded_matches(ledger, s)


def test_total_loss_is_only_suggested_when_realised_gains_can_offset_it():
    b = Book()
    acc = b.account()
    inst = b.instrument("Test Net Loss Ltd")
    b.buy(acc, inst, "2022-01-10", "100", "100000")
    b.buy(acc, inst, "2025-01-10", "100", "400000")
    b.price(inst, "2026-12-15", "1500")
    ledger = b.ledger()

    # 100 x 500 gain + 100 x 2,500 loss = 2,00,000 net loss. Nothing has been realised this year.
    report = tax_harvesting(ledger, FY, PAN)
    assert report.gain_suggestions == []
    assert report.loss_suggestions == []
    assert report.loss_offset_note is not None
    assert any(
        e.instrument_id == inst and e.reason_code == "no_offsettable_gains"
        for e in report.left_out
    )

    # Now realise a 3,00,000 long-term gain in the same year: the loss can be suggested.
    b2 = Book()
    acc2 = b2.account()
    inst2 = b2.instrument("Test Net Loss Ltd")
    b2.buy(acc2, inst2, "2022-01-10", "100", "100000")
    b2.buy(acc2, inst2, "2025-01-10", "100", "400000")
    b2.price(inst2, "2026-12-15", "1500")
    gainer = b2.instrument("Test Realised Gainer Ltd")
    b2.buy(acc2, gainer, "2021-01-01", "100", "100000")
    b2.sell(acc2, gainer, "2026-06-01", "100", "400000")
    ledger2 = b2.ledger()
    report2 = tax_harvesting(ledger2, FY, PAN)
    (loss,) = report2.loss_suggestions
    assert loss.instrument_id == inst2 and loss.units == D("200")
    assert loss.total_gain == D("-200000.00")
    assert loss.warnings and any(w.code == "exit_load_unknown" for w in loss.warnings)
    _assert_recorded_matches(ledger2, loss)


def test_gain_suggestions_share_remaining_headroom_and_keep_sellable_units():
    b = Book()
    acc = b.account()
    equity = b.instrument("A Test Equity Ltd")
    fund = b.instrument(
        "B Test Equity Fund",
        kind="mutual_fund",
        category="Equity Scheme",
        sub_category="Flexi Cap Fund",
    )
    b.buy(acc, equity, "2022-01-10", "100", "100000")  # 1,000 each; price 1,800 -> +80,000
    b.price(equity, "2026-12-15", "1800")
    b.buy(acc, fund, "2022-01-10", "1000", "100000")  # 100 each; price 180 -> +80,000
    b.price(fund, "2026-12-15", "180")
    ledger = b.ledger()
    gains = realized_gains(ledger, FY, PAN)
    assert gains.ltcg_112a_headroom == D("125000.00")

    report = tax_harvesting(ledger, FY, PAN)
    assert len(report.gain_suggestions) == 2
    assert sum(s.total_gain for s in report.gain_suggestions) == D("125000.00")
    by_inst = {s.instrument_id: s for s in report.gain_suggestions}
    assert by_inst[equity].units == D("100")  # whole shares
    fund_s = by_inst[fund]
    assert fund_s.units == D("562.500")  # fund statement decimals (3 places)
    assert (fund_s.units * 1000) == (fund_s.units * 1000).to_integral_value()
    assert fund_s.total_gain == D("45000.00")
    for s in report.gain_suggestions:
        _assert_recorded_matches(ledger, s)

    _, draft = _record_all(ledger, report.gain_suggestions)
    after = realized_gains(draft, FY, PAN)
    assert after.ltcg_112a_taxable <= gains.ltcg_112a_taxable
    assert after.estimated_ltcg_112a_tax <= gains.estimated_ltcg_112a_tax
    assert after.ltcg_112a_gain <= gains.ltcg_112a_exemption_limit


def test_loss_suggestions_respect_set_off_and_long_term_only_against_long_term():
    b = Book()
    acc = b.account()
    lt_loser = b.instrument("A Test Long Loss Ltd")
    st_loser = b.instrument("B Test Short Loss Ltd")
    b.buy(acc, lt_loser, "2022-01-10", "100", "200000")
    b.price(lt_loser, "2026-12-15", "1000")  # -1,00,000 long-term
    b.buy(acc, st_loser, "2026-10-01", "100", "200000")
    b.price(st_loser, "2026-12-15", "1000")  # -1,00,000 short-term
    # Realised this year: 30,000 long-term and 50,000 short-term gain.
    lt_gainer = b.instrument("C Test LT Gainer Ltd")
    b.buy(acc, lt_gainer, "2021-01-01", "10", "100000")
    b.sell(acc, lt_gainer, "2026-06-01", "10", "130000")
    st_gainer = b.instrument("D Test ST Gainer Ltd")
    b.buy(acc, st_gainer, "2026-04-10", "10", "100000")
    b.sell(acc, st_gainer, "2026-05-10", "10", "150000")
    ledger = b.ledger()

    report = tax_harvesting(ledger, FY, PAN)
    by_inst = {s.instrument_id: s for s in report.loss_suggestions}
    assert set(by_inst) == {lt_loser, st_loser}
    assert max(ZERO, -by_inst[lt_loser].long_term_gain) == D("30000.00")
    assert sum(max(ZERO, -s.long_term_gain) for s in report.loss_suggestions) == D("30000.00")
    assert sum(-s.total_gain for s in report.loss_suggestions) == D("80000.00")
    for s in report.loss_suggestions:
        _assert_recorded_matches(ledger, s)

    # With only short-term gains realised, a long-term loss has nothing it can offset.
    b2 = Book()
    acc2 = b2.account()
    lt_loser2 = b2.instrument("A Test Long Loss Ltd")
    b2.buy(acc2, lt_loser2, "2022-01-10", "100", "200000")
    b2.price(lt_loser2, "2026-12-15", "1000")
    st_gainer2 = b2.instrument("D Test ST Gainer Ltd")
    b2.buy(acc2, st_gainer2, "2026-04-10", "10", "100000")
    b2.sell(acc2, st_gainer2, "2026-05-10", "10", "150000")
    ledger2 = b2.ledger()
    report2 = tax_harvesting(ledger2, FY, PAN)
    assert report2.loss_suggestions == []
    assert report2.loss_offset_note is not None
    assert any(
        e.instrument_id == lt_loser2
        and e.reason_code == "long_term_loss_needs_long_term_gains"
        for e in report2.left_out
    )


# --- ELSS lock-in ------------------------------------------------------------------------------


def test_elss_locked_lot_stops_fifo_and_shows_unlock_date():
    b = Book()
    acc = b.account()
    elss = b.instrument(
        "Test ELSS Fund",
        kind="mutual_fund",
        category="Equity Scheme",
        sub_category="ELSS",
    )
    b.buy(acc, elss, "2021-01-10", "100", "100000")  # unlocked
    b.buy(acc, elss, "2024-06-10", "100", "100000")  # locked until 2027-06-10
    b.buy(acc, elss, "2025-02-10", "100", "100000")  # locked until 2028-02-10
    b.price(elss, "2026-12-15", "1500")
    ledger = b.ledger()

    report = tax_harvesting(ledger, FY, PAN)
    (s,) = report.gain_suggestions
    # Only the oldest unlocked 100 units; the locked lot stops FIFO after them.
    assert s.units == D("100")
    locked = [e for e in report.left_out if e.reason_code == "elss_locked"]
    assert [(e.units, e.unlocks_on) for e in locked] == [
        (D("100"), date(2027, 6, 10)),
        (D("100"), date(2028, 2, 10)),
    ]
    assert all("2027-06-10" in e.reason for e in locked if e.unlocks_on == date(2027, 6, 10))
    _assert_recorded_matches(ledger, s)

    # Oldest lot locked: nothing is suggested, and the unlock date is shown.
    b2 = Book()
    acc2 = b2.account()
    elss2 = b2.instrument(
        "Test ELSS Fund",
        kind="mutual_fund",
        category="Equity Scheme",
        sub_category="ELSS",
    )
    b2.buy(acc2, elss2, "2025-02-10", "100", "100000")
    b2.price(elss2, "2026-12-15", "1500")
    report2 = tax_harvesting(b2.ledger(), FY, PAN)
    assert report2.gain_suggestions == [] and report2.loss_suggestions == []
    (locked2,) = [e for e in report2.left_out if e.reason_code == "elss_locked"]
    assert locked2.units == D("100") and locked2.unlocks_on == date(2028, 2, 10)


def test_elss_status_comes_only_from_the_classifier_and_unknown_is_said():
    b = Book()
    acc = b.account()
    # Name says ELSS but the AMFI heading is a normal equity category: not ELSS.
    not_elss = b.instrument(
        "Test ELSS-named Flexi Cap Fund",
        kind="mutual_fund",
        category="Equity Scheme",
        sub_category="Flexi Cap Fund",
    )
    b.buy(acc, not_elss, "2021-01-10", "100", "100000")
    b.price(not_elss, "2026-12-15", "1500")
    report = tax_harvesting(b.ledger(), FY, PAN)
    assert [s.instrument_id for s in report.gain_suggestions] == [not_elss]
    assert not any(e.reason_code == "elss_locked" for e in report.left_out)

    # No AMFI category: ELSS status is not known, even when the name says ELSS, so the fund is
    # left out with that reason rather than guessing from the name.
    b2 = Book()
    acc2 = b2.account()
    unknown = b2.instrument("Test ELSS Tax Saver Fund", kind="mutual_fund")
    b2.buy(acc2, unknown, "2021-01-10", "100", "100000")
    b2.price(unknown, "2026-12-15", "1500")
    report2 = tax_harvesting(b2.ledger(), FY, PAN)
    assert report2.gain_suggestions == [] and report2.loss_suggestions == []
    (e,) = [e for e in report2.left_out if e.reason_code == "elss_unknown"]
    assert e.units == D("100") and "AMFI" in e.reason


# --- Left out reasons, warnings and guessed classes --------------------------------------------


def test_unknown_cost_date_price_stale_and_guessed_class_are_left_out_with_reasons():
    b = Book()
    acc = b.account()
    bad_cost = b.instrument("A Cost Unknown Ltd")
    b.buy(acc, bad_cost, "2022-01-10", "10", "10000", detail={"cost_known": False})
    b.price(bad_cost, "2026-12-15", "1500")

    bad_date = b.instrument("B Date Unknown Ltd")
    b.buy(acc, bad_date, "2022-01-10", "10", "10000", detail={"acquired_known": False})
    b.price(bad_date, "2026-12-15", "1500")

    no_price = b.instrument("C No Price Ltd")
    b.buy(acc, no_price, "2022-01-10", "10", "10000")

    stale = b.instrument("D Stale Price Ltd")
    b.buy(acc, stale, "2022-01-10", "10", "10000")
    b.price(stale, "2026-10-01", "1500")  # 75 days before 15 Dec 2026

    guessed = b.instrument(
        "E Guessed Balanced Fund",
        kind="mutual_fund",
        category="Hybrid Scheme",
        sub_category="Dynamic Asset Allocation or Balanced Advantage",
    )
    b.buy(acc, guessed, "2021-01-10", "100", "100000")
    b.price(guessed, "2026-12-15", "1500")
    ledger = b.ledger()
    report = tax_harvesting(ledger, FY, PAN)
    assert report.gain_suggestions == [] and report.loss_suggestions == []
    reasons = {(e.instrument_id, e.reason_code) for e in report.left_out}
    assert (bad_cost, "cost_unknown") in reasons
    assert (bad_date, "purchase_date_unknown") in reasons
    assert (no_price, "price_unknown") in reasons
    assert (stale, "price_stale") in reasons
    assert (guessed, "tax_class_guessed") in reasons
    stale_entry = next(e for e in report.left_out if e.reason_code == "price_stale")
    assert "2026-10-01" in stale_entry.reason


def test_guessed_class_short_term_loss_does_not_depend_on_the_class_and_is_allowed():
    b = Book()
    acc = b.account()
    guessed = b.instrument(
        "Test Guessed Balanced Fund",
        kind="mutual_fund",
        category="Hybrid Scheme",
        sub_category="Dynamic Asset Allocation or Balanced Advantage",
    )
    b.buy(acc, guessed, "2026-10-01", "100", "100000")  # held < 12 months
    b.price(guessed, "2026-12-15", "800")  # loss, short-term under every class
    gainer = b.instrument("Realised ST Gainer Ltd")
    b.buy(acc, gainer, "2026-04-10", "10", "100000")
    b.sell(acc, gainer, "2026-05-10", "10", "150000")  # 50,000 short-term gain
    ledger = b.ledger()
    report = tax_harvesting(ledger, FY, PAN)
    (loss,) = report.loss_suggestions
    assert loss.instrument_id == guessed and loss.total_gain < ZERO
    assert loss.short_term_gain == loss.total_gain
    assert any("guess" in note.lower() for note in loss.rule_notes)


def test_warnings_exit_load_short_term_and_bonus_stripping():
    # Short-term part warning (loss suggestion includes a short-term lot).
    b = Book()
    acc = b.account()
    inst = b.instrument("Test Mixed Terms Ltd")
    b.buy(acc, inst, "2022-01-10", "100", "100000")
    b.buy(acc, inst, "2026-10-01", "100", "300000")
    b.price(inst, "2026-12-15", "1500")
    gainer = b.instrument("Realised LT Gainer Ltd")
    b.buy(acc, gainer, "2021-01-01", "100", "100000")
    b.sell(acc, gainer, "2026-06-01", "100", "300000")
    ledger = b.ledger()
    report = tax_harvesting(ledger, FY, PAN)
    (loss,) = report.loss_suggestions
    codes = [w.code for w in loss.warnings]
    assert "exit_load_unknown" in codes
    assert "short_term_part" in codes
    assert any("short term" in w.message.lower() for w in loss.warnings if w.code == "short_term_part")

    # Bonus-stripping warning: a loss on a lot bought within 3 months before a bonus record date,
    # while bonus units are still held. The offset capacity limits the sale so bonus units remain.
    b2 = Book()
    acc2 = b2.account()
    bonus_inst = b2.instrument("Test Bonus Co Ltd")
    b2.buy(acc2, bonus_inst, "2026-07-01", "100", "100000")  # within 3 months before record date
    b2.bonus(bonus_inst, "2026-08-05", record_date="2026-08-01")
    b2.price(bonus_inst, "2026-12-15", "100")  # bought lot -90,000; bonus 100 units +10,000
    gainer2 = b2.instrument("Realised LT Gainer Ltd")
    b2.buy(acc2, gainer2, "2021-01-01", "100", "100000")
    b2.sell(acc2, gainer2, "2026-06-01", "100", "150000")  # 50,000 long-term gain to offset
    ledger2 = b2.ledger()
    report2 = tax_harvesting(ledger2, FY, PAN)
    (loss2,) = report2.loss_suggestions
    assert loss2.units < D("100")  # only part of the original lot, bonus still held
    assert any(w.code == "bonus_stripping" for w in loss2.warnings)
    assert any("bonus" in w.message.lower() for w in loss2.warnings if w.code == "bonus_stripping")


# --- Demo data and random portfolios: recording every suggestion gives the figure ---------------


def _record_each_and_check(ledger: Ledger, fy: str, pan: str) -> None:
    report = tax_harvesting(ledger, fy, pan)
    initial = realized_gains(ledger, fy, pan)
    all_gains = report.gain_suggestions + report.loss_suggestions
    for s in all_gains:
        _assert_recorded_matches(ledger, s, pan, fy)
    if report.gain_suggestions:
        assert sum(s.total_gain for s in report.gain_suggestions) <= max(
            ZERO, initial.ltcg_112a_headroom
        )
        _, draft = _record_all(ledger, report.gain_suggestions, pan=pan)
        after = realized_gains(draft, fy, pan)
        # The 112A exemption room is not exceeded and the 112A tax does not rise above the old.
        assert after.estimated_ltcg_112a_tax <= initial.estimated_ltcg_112a_tax
        assert after.ltcg_112a_taxable <= initial.ltcg_112a_exemption_limit
    if report.loss_suggestions:
        # Long-term loss suggestions only use long-term realised gains; total losses fit all gains.
        lt_gain, total_gain = _gain_capacities_for_test(initial)
        assert sum(max(ZERO, -s.long_term_gain) for s in report.loss_suggestions) <= lt_gain
        assert sum(max(ZERO, -s.total_gain) for s in report.loss_suggestions) <= total_gain


def _gain_capacities_for_test(report) -> tuple[Decimal, Decimal]:
    """Independent capacity in this test: gross positive net buckets by term (no carry-forward)."""
    from chavanni.core.tax.gains import _gain_groups

    groups = _gain_groups(report.rows)
    lt_g = sum((g for (b, _), g in groups.items() if b in ("112A", "112") and g > ZERO), ZERO)
    st_g = sum((g for (b, _), g in groups.items() if b in ("111A", "SLAB") and g > ZERO), ZERO)
    lt_l = sum((-g for (b, _), g in groups.items() if b in ("112A", "112") and g < ZERO), ZERO)
    st_l = sum((-g for (b, _), g in groups.items() if b in ("111A", "SLAB") and g < ZERO), ZERO)
    lt_after = max(ZERO, lt_g - lt_l)
    lt_rem = max(ZERO, lt_after - st_l)
    st_rem = max(ZERO, st_g - max(ZERO, st_l - lt_after))
    return lt_rem, lt_rem + st_rem


def test_demo_data_record_every_suggestion_and_gain_limit(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    conn.close()
    conn = connect_rw(cfg.db_path)
    ledger = load_ledger(conn)
    conn.close()
    for pan in sorted(ledger.pans):
        _record_each_and_check(ledger, FY, pan)
    # The demo ELSS fund is locked and is never suggested.
    meera = "FGHIJ5678K"
    report = tax_harvesting(ledger, FY, meera)
    names = {s.instrument_name for s in report.gain_suggestions + report.loss_suggestions}
    assert "Kotak ELSS Tax Saver Fund - Regular Growth" not in names
    assert any(e.reason_code == "elss_locked" for e in report.left_out)


def _random_book(seed: int) -> tuple[Book, str]:
    import random

    rng = random.Random(seed)
    b = Book(as_of=date(2026, 12, 15))
    accounts = [b.account(f"TestBroker · R{i}") for i in range(3)]
    # Prior realised gains and losses so loss suggestions have something to offset and the
    # headroom is non-trivial.
    gainer = b.instrument("00 Random Gainer Ltd")
    loser = b.instrument("00 Random Loser Ltd")
    acc0 = accounts[0]
    if rng.random() < 0.8:
        b.buy(acc0, gainer, "2021-01-01", "100", "100000")
        b.sell(acc0, gainer, "2026-06-01", "100", str(D(rng.choice(["150000", "300000", "90000"]))))
    if rng.random() < 0.8:
        b.buy(acc0, loser, "2021-02-01", "100", "180000")
        b.sell(acc0, loser, "2026-06-15", "100", str(D(rng.choice(["90000", "140000", "210000"]))))
    # Instruments: shares, a normal fund, an ELSS fund, a guessed fund, a debt fund.
    shares = [b.instrument(f"Random Share {i} Ltd") for i in range(3)]
    normal_fund = b.instrument(
        "Random Equity Fund",
        kind="mutual_fund",
        category="Equity Scheme",
        sub_category="Flexi Cap Fund",
    )
    elss = b.instrument(
        "Random ELSS Fund",
        kind="mutual_fund",
        category="Equity Scheme",
        sub_category="ELSS",
    )
    debt = b.instrument(
        "Random Debt Fund",
        kind="mutual_fund",
        category="Debt Scheme",
        sub_category="Liquid Fund",
    )
    guessed = b.instrument(
        "Random Balanced Fund",
        kind="mutual_fund",
        category="Hybrid Scheme",
        sub_category="Dynamic Asset Allocation or Balanced Advantage",
    )
    symbols = shares + [normal_fund, elss, debt, guessed]
    for symbol in symbols:
        acc = rng.choice(accounts)
        kind = b.instruments[symbol].kind
        old = rng.choice(["2021-03-01", "2022-06-01", "2023-04-01", "2024-09-01"])
        recent = "2026-10-01"
        for day, qty in ((old, "100" if kind == "equity" else "1000"), (recent, "50" if kind == "equity" else "500")):
            if rng.random() < 0.75:
                amount = qty and str(D(qty) * D(rng.choice(["100", "200", "300"])))
                b.buy(acc, symbol, day, qty, amount)
        if kind == "equity" and rng.random() < 0.35:
            # A split or bonus on this share.
            if rng.random() < 0.5:
                b.actions[symbol].append(
                    CorporateAction(
                        id=1000 + symbol,
                        instrument_id=symbol,
                        action_kind="SPLIT",
                        ex_date=date(2025, 3, 1),
                        record_date=None,
                        ratio_num=D(2),
                        ratio_den=D(1),
                        detail={},
                        source="test",
                        allotment_date=None,
                    )
                )
            else:
                b.bonus(symbol, "2024-11-01")
        b.price(symbol, "2026-12-15", rng.choice(["80", "100", "120", "150", "200", "320"]))
        if rng.random() < 0.2:
            # An intraday round trip in one account (speculative, never capital gains).
            acc_i = rng.choice(accounts)
            b.buy(acc_i, symbol, "2026-11-20", "10", "1000", detail={"order_execution_time": "09:15:00"})
            b.sell(acc_i, symbol, "2026-11-20", "10", "900", detail={"order_execution_time": "14:00:00"})
    return b, PAN


@pytest.mark.parametrize("seed", range(12))
def test_random_portfolios_record_every_suggestion_and_keep_limits(seed: int) -> None:
    b, pan = _random_book(seed)
    ledger = b.ledger()
    report = tax_harvesting(ledger, FY, pan)
    # Locked ELSS units are never part of a suggestion.
    elss_ids = [
        i.id
        for i in ledger.instruments.values()
        if i.name == "Random ELSS Fund"
    ]
    for s in report.gain_suggestions + report.loss_suggestions:
        if s.instrument_id in elss_ids:
            # Only the old 2021 lot (unlocked) may be sold; never the 2026 lot.
            assert s.units <= D("1000")
    _record_each_and_check(ledger, FY, pan)


def test_loss_budgets_share_gains_after_a_short_term_loss_uses_long_term_gains_first():
    b = Book()
    acc = b.account()
    st_loser = b.instrument("A Test ST Loss Ltd")
    b.buy(acc, st_loser, "2026-10-01", "100", "250000")
    b.price(st_loser, "2026-12-15", "1000")  # -1,50,000 short-term
    lt_loser = b.instrument("B Test LT Loss Ltd")
    b.buy(acc, lt_loser, "2022-01-10", "100", "200000")
    b.price(lt_loser, "2026-12-15", "1000")  # -1,00,000 long-term
    lt_gainer = b.instrument("C Realised LT Gainer Ltd")
    b.buy(acc, lt_gainer, "2021-01-01", "100", "100000")
    b.sell(acc, lt_gainer, "2026-06-01", "100", "200000")  # +1,00,000 LT
    st_gainer = b.instrument("D Realised ST Gainer Ltd")
    b.buy(acc, st_gainer, "2026-04-10", "100", "100000")
    b.sell(acc, st_gainer, "2026-05-10", "100", "200000")  # +1,00,000 ST
    report = tax_harvesting(b.ledger(), FY, PAN)
    assert [s.instrument_id for s in report.loss_suggestions] == [st_loser]
    assert report.loss_suggestions[0].total_gain == D("-150000.00")
    assert any(
        e.instrument_id == lt_loser
        and e.reason_code == "long_term_loss_needs_long_term_gains"
        for e in report.left_out
    )

def test_mixed_term_loss_suggestion_keeps_the_long_term_gain_and_short_term_loss_split():
    b = Book()
    acc = b.account()
    inst = b.instrument("Test Mixed Sign Ltd")
    b.buy(acc, inst, "2022-01-10", "100", "100000")  # LT gain at price 1,600: +60,000
    b.buy(acc, inst, "2026-10-01", "100", "300000")  # ST loss: 1,60,000 - 3,00,000 = -1,40,000
    b.price(inst, "2026-12-15", "1600")
    gainer = b.instrument("Realised Gainer Ltd")
    b.buy(acc, gainer, "2021-01-01", "100", "100000")
    b.sell(acc, gainer, "2026-06-01", "100", "300000")  # +2,00,000 LT gain
    ledger = b.ledger()
    report = tax_harvesting(ledger, FY, PAN)
    (loss,) = report.loss_suggestions
    assert loss.units == D("200")
    assert loss.short_term_gain == D("-140000.00")
    assert loss.long_term_gain == D("60000.00")
    assert loss.total_gain == D("-80000.00")
    assert any(w.code == "short_term_part" for w in loss.warnings)
    _assert_recorded_matches(ledger, loss)


def test_api_and_mcp_get_tax_harvesting_show_the_same_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test One', 1, '2026-01-01')",
            (PAN,),
        )
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', 'T1', ?, '2026-01-01')",
                (PAN,),
            ).lastrowid
        )
        inst = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name, category, sub_category)"
                " VALUES ('equity', 'INE000T99A01', 'Test Tech Ltd', 'Equity', 'IT')"
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity,
                price, amount, fees, source_kind, dedup_key, detail, created_at)
            VALUES ('BUY', ?, ?, '2021-01-10', '100', '1000', '100000', '0', 'manual', 'b1', '{}', '2026-01-01')
            """,
            (acc, inst),
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-15', 'nse_bhavcopy', '1500')",
            (inst,),
        )
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    meta = client.get("/api/meta").json()
    pid = meta["pans"][0]["pan_id"]
    fy = meta["current_fy"]
    api = client.get(f"/api/gains/harvest?fy={fy}&pan_id={pid}").json()
    res = asyncio.run(
        create_mcp_server(cfg).call_tool("get_tax_harvesting", {"pan": PAN, "fy": fy})
    )
    sc = getattr(res, "structured_content", None)
    payload = sc.get("result", sc) if isinstance(sc, dict) else res
    for key in (
        "fy",
        "ltcg_112a_realized",
        "ltcg_112a_limit",
        "ltcg_112a_headroom",
        "estimate_note",
        "stcg_realized",
        "excluded_sales_count",
        "totals_complete",
        "headroom_note",
        "loss_offset_note",
        "option_note",
        "rows_filter",
    ):
        assert api[key] == payload[key], key

    def strip_owner(items: list[dict]) -> list[dict]:
        return [{k: v for k, v in item.items() if k != "owner_pan"} for item in items]

    assert api["gain_suggestions"] == strip_owner(payload["gain_suggestions"])
    assert api["loss_suggestions"] == strip_owner(payload["loss_suggestions"])
    assert api["left_out"] == strip_owner(payload["left_out"])

    # The bucket filter is available in both the API and MCP, with the same rows.
    api_bucket = client.get(f"/api/gains/harvest?fy={fy}&pan_id={pid}&bucket=stocks").json()
    res_bucket = asyncio.run(
        create_mcp_server(cfg).call_tool(
            "get_tax_harvesting", {"pan": PAN, "fy": fy, "bucket": "stocks"}
        )
    )
    sc_bucket = getattr(res_bucket, "structured_content", None)
    payload_bucket = sc_bucket.get("result", sc_bucket) if isinstance(sc_bucket, dict) else res_bucket
    assert api_bucket["rows_filter"] == payload_bucket["rows_filter"] == "stocks"
    assert api_bucket["gain_suggestions"] == strip_owner(payload_bucket["gain_suggestions"])

    # Reading harvesting options writes nothing to the ledger.
    with sqlite3.connect(cfg.db_path) as raw:
        events_after = raw.execute("SELECT * FROM ledger_events ORDER BY id").fetchall()
    assert len(events_after) == 1
    (sug,) = api["gain_suggestions"]
    assert sug["units"] == "100.0000" and sug["total_gain"] == "50000.00"
    for old in (
        "lot_id",
        "acq_date",
        "holding_days",
        "holding_from",
        "cost_basis",
        "market_value",
        "unrealized_gain",
        "term",
        "eligible_for",
        "rule_note",
    ):
        assert old not in sug
    assert "gain_candidates" not in payload and "loss_candidates" not in payload
    assert "gain_harvest_candidates" not in api and "loss_harvest_candidates" not in api
    assert "not advice" in payload["option_note"].lower()
    assert "chartered accountant" in payload["option_note"].lower()


def test_non_equity_fund_loss_is_covered_and_says_short_term():
    b = Book()
    acc = b.account()
    debt = b.instrument(
        "Test Liquid Fund",
        kind="mutual_fund",
        category="Debt Scheme",
        sub_category="Liquid Fund",
    )
    b.buy(acc, debt, "2024-05-01", "1000", "200000")  # >12 months but specified: always STCG
    b.price(debt, "2026-12-15", "100")
    gainer = b.instrument("Realised ST Gainer Ltd")
    b.buy(acc, gainer, "2026-04-10", "10", "100000")
    b.sell(acc, gainer, "2026-05-10", "10", "250000")  # 1,50,000 short-term gain
    ledger = b.ledger()
    report = tax_harvesting(ledger, FY, PAN)
    (loss,) = report.loss_suggestions
    assert loss.instrument_id == debt and loss.units == D("1000")
    assert (loss.short_term_gain, loss.long_term_gain, loss.total_gain) == (
        D("-100000.00"),
        D("0.00"),
        D("-100000.00"),
    )
    assert any(w.code == "short_term_part" for w in loss.warnings)
    assert any(w.code == "exit_load_unknown" for w in loss.warnings)
    _assert_recorded_matches(ledger, loss)


def test_one_suggestion_per_account_even_for_the_same_instrument():
    b = Book()
    acc1 = b.account("TestBroker · A1")
    acc2 = b.account("TestBroker · A2")
    inst = b.instrument("Test Shared Holding Ltd")
    b.buy(acc1, inst, "2022-01-10", "100", "100000")
    b.buy(acc2, inst, "2023-01-10", "100", "150000")
    b.price(inst, "2026-12-15", "1600")
    ledger = b.ledger()
    report = tax_harvesting(ledger, FY, PAN)
    assert len(report.gain_suggestions) == 2
    by_acc = {s.account_id: s for s in report.gain_suggestions}
    assert set(by_acc) == {acc1, acc2}
    assert by_acc[acc1].total_gain == D("60000.00")
    assert by_acc[acc2].total_gain == D("10000.00")
    for s in report.gain_suggestions:
        _assert_recorded_matches(ledger, s)
    _, draft = _record_all(ledger, report.gain_suggestions)
    after = realized_gains(draft, FY, PAN)
    assert after.estimated_ltcg_112a_tax == D("0.00")
