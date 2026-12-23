"""Stored INR rates, and the rupee value of amounts held in a foreign-currency deposit."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from chavanni.core.fx import (
    BASE_CURRENCY,
    FX_RATE_KIND,
    FX_SOURCE_BANK,
    FX_SOURCE_BLENDED,
    FX_SOURCE_ECB,
    FX_SOURCE_LABELS,
    FX_SOURCE_YAHOO,
    TT_BUY_RATE_KEY,
    format_fx_rate,
    format_native,
    fx_ticker,
)
from chavanni.core.ledger.cash import FIXED_DEPOSIT_KIND
from chavanni.core.ledger.models import HoldingSummary, Instrument, Ledger, LedgerEvent

# A latest rate older than this marks an open foreign deposit's value as estimated.
FX_STALE_DAYS = 7
# Which source counts when two have a rate for one day (highest wins).
_SOURCE_RANK = {FX_SOURCE_YAHOO: 1, FX_SOURCE_BLENDED: 2, FX_SOURCE_ECB: 3}


@dataclass(frozen=True, slots=True)
class FxRate:
    rate: Decimal  # rupees for one unit of the currency
    as_of: date
    source: str | None


def foreign_currency(inst: Instrument | None) -> str | None:
    """The currency of a foreign-currency deposit; None for everything held in rupees."""
    if inst is None or inst.kind != FIXED_DEPOSIT_KIND:
        return None
    code = (inst.currency or BASE_CURRENCY).strip().upper()
    return None if code in ("", BASE_CURRENCY) else code


def _series(ledger: Ledger, currency: str) -> tuple[list[date], list[FxRate]]:
    key = ("fx_series", currency)
    found = ledger.memo.get(key)
    if found is None:
        ticker = fx_ticker(currency)
        best: dict[date, tuple[int, FxRate]] = {}
        for inst in ledger.instruments.values():
            if inst.kind != FX_RATE_KIND or inst.ticker != ticker:
                continue
            for point in ledger.prices_by_inst.get(inst.id, ()):
                rank = _SOURCE_RANK.get(point.source, 0)
                if point.price > 0 and (point.as_of not in best or rank >= best[point.as_of][0]):
                    best[point.as_of] = (rank, FxRate(point.price, point.as_of, point.source))
        days = sorted(best)
        found = ledger.memo[key] = (days, [best[day][1] for day in days])
    return found


def fx_rate_on(ledger: Ledger, currency: str, on: date) -> FxRate | None:
    """The newest stored rate on or before `on`; None when there is none. INR is 1."""
    if currency == BASE_CURRENCY:
        return FxRate(Decimal("1"), on, None)
    days, rates = _series(ledger, currency)
    idx = bisect_right(days, on) - 1
    return rates[idx] if idx >= 0 else None


def event_inr(ledger: Ledger, ev: LedgerEvent, value: Decimal | None = None) -> Decimal | None:
    """`value` (default the event amount) in rupees at the event date's rate; None if unknown."""
    amount = ev.amount if value is None else value
    currency = foreign_currency(ledger.instruments.get(ev.instrument_id))
    if currency is None:
        return amount
    found = fx_rate_on(ledger, currency, ev.trade_date)
    return None if found is None else amount * found.rate


def income_rate(ledger: Ledger, ev: LedgerEvent, currency: str) -> FxRate | None:
    """The rate an income entry is taxed at: the bank rate the user entered, else the credit date's."""
    entered = ev.detail.get(TT_BUY_RATE_KEY) if ev.event_type == "INTEREST" else None
    if entered:
        return FxRate(Decimal(str(entered)), ev.trade_date, FX_SOURCE_BANK)
    return fx_rate_on(ledger, currency, ev.trade_date)


def holding_fx_text(h: HoldingSummary) -> dict[str, str | None]:
    """A foreign-currency deposit's balance and latest rate for display; nothing for the rest."""
    currency = h.native_currency
    if currency is None:
        return {}
    return {
        "native_currency": currency,
        "native_balance": format_native(h.native_balance, currency),
        "fx_rate": None if h.fx_rate is None else format_fx_rate(h.fx_rate, currency),
        "fx_rate_date": h.fx_rate_date.isoformat() if h.fx_rate_date else None,
        "fx_rate_source": FX_SOURCE_LABELS.get(h.fx_rate_source or "", h.fx_rate_source),
    }
