"""Foreign-currency fixed deposits: rupee value, cost, gain, flows and income at stored rates."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from chavanni.core.analytics.income import compute_income, export_income_csv
from chavanni.core.analytics.overview import compute_overview
from chavanni.core.analytics.returns import (
    _portfolio_values_on_dates,
    portfolio_cashflows,
    portfolio_totals,
    returns_left_out,
    twr_and_series,
)
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_checkpoints
from chavanni.core.ledger.fx_rates import event_inr, fx_rate_on
from chavanni.core.ledger.quality import (
    COST_UNKNOWN,
    FX_RATE_MISSING,
    PRICE_MISSING,
    PRICE_STALE,
    holding_quality,
)
from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.pack import build_tax_pack

PAN = "QQQQQ1111Q"  # allow-listed made-up sample PANs
PAN2 = "WWWWW1234W"
AS_OF = date(2026, 6, 30)
D = Decimal


class Book:
    def __init__(self, tmp_path):
        self.cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
        self.cfg.ensure_dirs()
        migrate(self.cfg.db_path)
        self.conn = connect_rw(self.cfg.db_path)
        self._rates: dict[str, int] = {}
        self._n = 0
        with write_tx(self.conn):
            for account_id, pan in ((1, PAN), (2, PAN2)):
                self.conn.execute(
                    "INSERT INTO pans (pan, label, is_primary, created_at, pan_id) VALUES (?,?,?,?,?)",
                    (pan, f"Person {account_id}", int(account_id == 1), "2026-01-01", f"p{account_id:012d}"),
                )
                self.conn.execute(
                    "INSERT INTO accounts (id, kind, institution, external_id, owner_pan, created_at)"
                    " VALUES (?, 'fixed_income', 'Test Bank', ?, ?, '2026-01-01')",
                    (account_id, f"ACC-{account_id}", pan),
                )

    def instrument(self, kind, name, currency="INR", ticker=None, metadata=None) -> int:
        with write_tx(self.conn):
            return self.conn.execute(
                "INSERT INTO instruments (kind, name, currency, ticker, metadata) VALUES (?,?,?,?,?)",
                (kind, name, currency, ticker, json.dumps(metadata or {})),
            ).lastrowid

    def deposit(self, currency="USD", *, summary=False) -> int:
        self._n += 1
        terms = {"fixed_deposit": {"tracking": "summary"}} if summary else {}
        return self.instrument("fixed_deposit", f"FD {currency} {self._n}", currency, metadata=terms)

    def rate(self, currency, day, price, source="frankfurter_ecb") -> None:
        if currency not in self._rates:
            self._rates[currency] = self.instrument("fx_rate", currency, ticker=f"{currency}INR")
        with write_tx(self.conn):
            self.conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?,?,?,?)",
                (self._rates[currency], day, source, price),
            )

    def event(self, instrument_id, event_type, day, amount, account_id=1) -> None:
        self._n += 1
        currency = self.conn.execute(
            "SELECT currency FROM instruments WHERE id = ?", (instrument_id,)
        ).fetchone()[0]
        with write_tx(self.conn):
            self.conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity,"
                " price, amount, currency, source_kind, dedup_key, created_at)"
                " VALUES (?,?,?,?,'1','1',?,?,'manual',?,'2026-01-01')",
                (event_type, account_id, instrument_id, day, amount, currency, f"k{self._n}"),
            )

    def load(self, as_of=AS_OF, **kwargs):
        return load_ledger(self.conn, as_of=as_of, **kwargs)


@pytest.fixture
def book(tmp_path):
    book = Book(tmp_path)
    yield book
    book.conn.close()


def holdings(ledger, **kwargs):
    return {h.instrument_id: h for h in compute_holdings(ledger, **kwargs)}


def usd_with_interest(book) -> int:
    fd = book.deposit()
    book.rate("USD", "2026-01-05", "80")
    book.rate("USD", "2026-04-01", "82")
    book.rate("USD", "2026-06-30", "85")
    book.event(fd, "CONTRIBUTION", "2026-01-05", "1000")
    book.event(fd, "INTEREST", "2026-04-01", "50")
    return fd


def test_value_cost_and_gain_split(book):
    fd = usd_with_interest(book)
    h = holdings(book.load())[fd]
    assert (h.native_currency, h.native_balance) == ("USD", D("1050"))
    assert (h.fx_rate, h.fx_rate_date, h.fx_rate_source) == (D("85"), AS_OF, "frankfurter_ecb")
    assert h.market_value == h.latest_price == D("89250")
    assert h.cost_basis == D("80000")
    assert h.unrealized_gain == D("9250")
    assert (h.fx_interest_gain, h.fx_currency_gain) == (D("4100"), D("5150"))
    assert h.xirr_pct > 0 and h.price_date == AS_OF


def test_contributions_at_different_rates_eur_and_partial_withdrawal(book):
    fd = book.deposit("EUR")
    for day, price in (("2026-01-05", "90"), ("2026-02-02", "100"), ("2026-03-02", "95"),
                       ("2026-06-30", "110")):
        book.rate("EUR", day, price)
    book.event(fd, "CONTRIBUTION", "2026-01-05", "100")
    book.event(fd, "CONTRIBUTION", "2026-02-02", "300")
    book.event(fd, "INTEREST", "2026-02-02", "100")
    book.event(fd, "WITHDRAWAL", "2026-03-02", "250")
    h = holdings(book.load())[fd]
    # Half of the 500 balance left: half the 39000 cost and half the 10000 interest remain.
    assert (h.native_balance, h.market_value, h.cost_basis) == (D("250"), D("27500"), D("19500"))
    assert (h.fx_interest_gain, h.fx_currency_gain) == (D("5000"), D("3000"))
    assert h.fx_interest_gain + h.fx_currency_gain == h.unrealized_gain


def test_full_withdrawal_then_renewal_starts_clean(book):
    fd = book.deposit()
    book.rate("USD", "2026-02-02", "82")
    book.rate("USD", "2026-03-02", "84")
    # The first money has no rate; once it has all left, the renewal's cost is known.
    book.event(fd, "CONTRIBUTION", "2026-01-05", "1000")
    book.event(fd, "WITHDRAWAL", "2026-02-02", "1000")
    book.event(fd, "CONTRIBUTION", "2026-03-02", "500")
    ledger = book.load()
    h = holdings(ledger)[fd]
    assert (h.cost_basis, h.market_value, h.fx_interest_gain) == (D("42000"), D("42000"), D("0"))
    # That old flow still has no rupee amount, so there is no return.
    assert COST_UNKNOWN in returns_left_out(ledger).reasons[fd]


def test_snapshot_deposit_values_at_latest_rate(book):
    fd = book.deposit(summary=True)
    book.rate("USD", "2026-06-29", "85")
    book.event(fd, "VALUATION", "2026-06-01", "2000")
    h = holdings(book.load())[fd]
    assert (h.native_balance, h.market_value) == (D("2000"), D("170000"))
    assert h.cost_basis is None and h.unrealized_gain is None and h.fx_currency_gain is None
    assert h.balance_only and h.price_date == date(2026, 6, 1)


def test_rate_lookup_uses_previous_day_and_preferred_source(book):
    fd = book.deposit()
    book.rate("USD", "2026-01-02", "80", "yahoo_fx")
    book.rate("USD", "2026-01-02", "81")
    book.rate("USD", "2026-01-05", "90")
    book.event(fd, "CONTRIBUTION", "2026-01-04", "10")  # a Sunday
    ledger = book.load()
    assert fx_rate_on(ledger, "USD", date(2026, 1, 4)).rate == D("81")
    assert fx_rate_on(ledger, "USD", date(2026, 1, 1)) is None
    assert fx_rate_on(ledger, "INR", date(2026, 1, 1)).rate == 1
    assert event_inr(ledger, ledger.events[0]) == D("810")


def test_no_rate_at_all_is_unpriced_not_one_to_one(book):
    fd = book.deposit()
    book.event(fd, "CONTRIBUTION", "2026-01-05", "1000")
    book.event(fd, "INTEREST", "2026-04-01", "50")
    ledger = book.load()
    h = holdings(ledger)[fd]
    assert h.native_balance == D("1050")
    assert h.market_value is None and h.cost_basis is None and h.xirr_pct is None
    codes = {r.code for r in holding_quality(ledger, h).reasons}
    assert {PRICE_MISSING, COST_UNKNOWN} <= codes
    totals = portfolio_totals(ledger, [h])
    assert totals.net_worth is None and totals.unpriced_count == 1
    assert portfolio_cashflows(ledger, exclude_instruments={fd}) == []
    assert _portfolio_values_on_dates(ledger, [AS_OF]) == [(D("0"), D("0"))]

    report = compute_income(ledger, "2026-27")
    (entry,) = report.events
    assert entry.amount == 0 and not entry.amount_known
    assert entry.taxable_amount is None and report.taxable_interest is None
    assert FX_RATE_MISSING in {r.code for r in report.quality.reasons}
    assert report.quality.state != "exact"
    assert ",unknown,unknown,unknown," in export_income_csv(report)
    pack = build_tax_pack(ledger=ledger, gains=realized_gains(ledger, pan=PAN, fy="2026-27"),
                          income=compute_income(ledger, "2026-27", pan=PAN))
    assert not pack.complete and any(m.status == "fx_rate_missing" for m in pack.missing)


def test_rate_missing_only_for_first_contribution(book):
    fd = book.deposit()
    book.rate("USD", "2026-02-02", "82")
    book.event(fd, "CONTRIBUTION", "2026-01-05", "1000")
    book.event(fd, "CONTRIBUTION", "2026-02-02", "1000")
    ledger = book.load()
    h = holdings(ledger)[fd]
    assert h.market_value == D("164000")
    assert h.cost_basis is None and not h.cost_known and h.fx_interest_gain is None
    assert COST_UNKNOWN in returns_left_out(ledger).twr_reasons[fd]


def test_returns_follow_the_rate_without_any_interest(book):
    fd = book.deposit()
    book.rate("USD", "2026-01-05", "80")
    book.rate("USD", "2026-06-30", "72")
    book.event(fd, "CONTRIBUTION", "2026-01-05", "1000")
    ledger = book.load()
    assert holdings(ledger)[fd].xirr_pct < 0
    series = twr_and_series(ledger, date(2026, 1, 1), AS_OF)
    assert series.twr_pct == D("-10.0")
    assert portfolio_cashflows(ledger) == [(date(2026, 1, 5), D("-80000"))]


def test_history_uses_each_dates_rate_and_interest_is_not_a_flow(book):
    usd_with_interest(book)
    ledger = book.load()
    days = [date(2026, 1, 31), date(2026, 4, 30), AS_OF]
    assert _portfolio_values_on_dates(ledger, days) == [
        (D("80000"), D("80000")), (D("86100"), D("80000")), (D("89250"), D("80000")),
    ]
    (series,) = replay_checkpoints(ledger, days).values()
    assert [c[0] for c in series] == [D("1000"), D("1050"), D("1050")]
    assert twr_and_series(ledger, date(2026, 1, 1), AS_OF).twr_pct == D("11.6")


def test_monthly_cashflow_and_income_are_in_rupees(book):
    usd_with_interest(book)
    ledger = book.load()
    overview = compute_overview(
        ledger, book.conn, book.cfg, pan=None, bucket="all", period="1y", today=AS_OF
    )
    january = next(m for m in overview.monthly_cashflows if m.month_key == "2026-01")
    assert january.inflow == "80000.00"
    report = compute_income(ledger, "2026-27")
    (entry,) = report.events
    assert (entry.amount, entry.native_amount, entry.fx_rate) == (D("4100.00"), D("50"), D("82"))
    assert entry.taxable_amount == report.taxable_interest == D("4100.00")
    assert entry.rule_status == "not_verified"


def test_mixed_currencies_owners_and_filtered_load(book):
    usd = usd_with_interest(book)
    inr = book.deposit("INR")
    book.event(inr, "CONTRIBUTION", "2026-01-05", "10000")
    book.event(usd, "CONTRIBUTION", "2026-04-01", "100", account_id=2)
    ledger = book.load()
    rows = list(compute_holdings(ledger))
    totals = portfolio_totals(ledger, rows)
    assert totals.net_worth == D("89250") + D("8500") + D("10000")
    assert totals.invested == D("80000") + D("8200") + D("10000")
    assert holdings(ledger, pan=PAN2)[usd].market_value == D("8500")
    rupee = holdings(ledger)[inr]
    assert rupee.market_value == D("10000") and rupee.native_currency is None
    assert holdings(book.load(instrument_ids=[usd]))[usd].market_value == D("97750")


def test_old_latest_rate_marks_the_value_estimated(book):
    fd = book.deposit()
    book.rate("USD", "2026-06-22", "85")
    book.event(fd, "CONTRIBUTION", "2026-06-22", "1000")

    def codes(as_of):
        ledger = book.load(as_of)
        return {r.code for r in holding_quality(ledger, holdings(ledger)[fd]).reasons}

    assert PRICE_STALE not in codes(date(2026, 6, 29))
    assert PRICE_STALE in codes(AS_OF)
