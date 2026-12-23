"""Supported foreign currencies and the names their INR rates are stored under."""

from __future__ import annotations

from decimal import Decimal

BASE_CURRENCY = "INR"
# A rate is stored as a `prices` row of a pseudo-instrument: rupees for one unit of the currency.
FX_RATE_KIND = "fx_rate"

ECB_CURRENCIES = ("USD", "EUR", "GBP", "JPY", "AUD", "CAD", "SGD", "CHF")
# The ECB publishes no Gulf rates; these come from Frankfurter's blend of central-bank rates.
GULF_CURRENCIES = ("AED", "SAR", "QAR", "KWD", "OMR", "BHD")
FOREIGN_CURRENCIES = ECB_CURRENCIES + GULF_CURRENCIES
SUPPORTED_CURRENCIES = (BASE_CURRENCY, *FOREIGN_CURRENCIES)

FX_SOURCE_ECB = "frankfurter_ecb"
FX_SOURCE_BLENDED = "frankfurter_blended"
FX_SOURCE_YAHOO = "yahoo_fx"
# Not a feed: the bank's TT buying rate the user entered on one interest credit, for tax only.
FX_SOURCE_BANK = "bank_rate"
TT_BUY_RATE_KEY = "tt_buy_rate"
FX_SOURCE_LABELS = {
    FX_SOURCE_ECB: "ECB",
    FX_SOURCE_BLENDED: "Frankfurter blended",
    FX_SOURCE_YAHOO: "Yahoo",
    FX_SOURCE_BANK: "Bank rate",
}

_MINOR_UNITS = {"JPY": 0, "KWD": 3, "OMR": 3, "BHD": 3}


def normalize_currency(value: str | None) -> str:
    """Return a supported currency code; blank means INR."""
    code = (value or "").strip().upper() or BASE_CURRENCY
    if code not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Use one of these currencies: {', '.join(SUPPORTED_CURRENCIES)}.")
    return code


def currency_decimals(currency: str) -> int:
    return _MINOR_UNITS.get(currency, 2)


def fx_ticker(currency: str) -> str:
    return f"{currency}{BASE_CURRENCY}"


def format_native(value: Decimal, currency: str) -> str:
    return f"{value:.{currency_decimals(currency)}f}"


def native_text(value: Decimal, currency: str) -> str:
    """An amount for a sentence, for example "USD 1,500.00"."""
    return f"{currency} {value:,.{currency_decimals(currency)}f}"


def format_fx_rate(rate: Decimal, currency: str) -> str:
    return f"{rate:.{6 if currency == 'JPY' else 4}f}"
