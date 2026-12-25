"""Plain words for the codes that are stored and sent, for sentences and printed pages.

API values, CSV files and stored values stay codes. `frontend/src/lib/labels.ts` has the same
words, and a test keeps the two alike.
"""

from __future__ import annotations

import re

ACCOUNT_KIND_LABELS = {
    "mf_folio": "Mutual fund folio",
    "demat": "Demat",
    "broker": "Broker",
    "fixed_income": "EPF, PPF or deposit",
    "manual": "Entered by hand",
    "nps": "NPS",
}
INSTRUMENT_KIND_LABELS = {
    "equity": "Share",
    "mutual_fund": "Mutual fund",
    "etf": "ETF",
    "sgb": "SGB",
    "epf": "EPF",
    "ppf": "PPF",
    "nps": "NPS",
    "fixed_deposit": "Fixed deposit",
    "custom": "Custom asset",
}
PRICE_SOURCE_LABELS = {
    "nse_bhavcopy": "NSE Bhavcopy",
    "bse_bhavcopy": "BSE Bhavcopy",
    "amfi_nav": "AMFI NAV",
    "protean_nps_nav": "Protean NPS NAV",
    "yahoo_historical": "Yahoo Finance",
    "yahoo_us": "Yahoo Finance (US)",
    "manual": "Entered by hand",
}


def _sentence_case(code: str) -> str:
    words = re.sub(r"\b(sgb|rsu|nps)\b", lambda m: m.group().upper(), code.replace("_", " ").lower())
    return words[:1].upper() + words[1:]


def account_kind_label(kind: str) -> str:
    return ACCOUNT_KIND_LABELS.get(kind) or _sentence_case(kind)


def instrument_kind_label(kind: str) -> str:
    return INSTRUMENT_KIND_LABELS.get(kind) or _sentence_case(kind)


def event_type_label(event_type: str) -> str:
    """`SWITCH_IN` as a person would write it: Switch in."""
    return _sentence_case(event_type)


def without_rule_refs(text: str) -> str:
    """A tax note without its `docs/tax-rules.md#…` references, which only help an app or a developer."""
    text = re.sub(r"\s*\(docs/[^)]+\)", "", text)
    text = re.sub(r"(?:;| —) docs/[^)]+(?=\))", "", text)
    return re.sub(r"\s*See docs/\S+?\.(?=\s|$)", "", text).strip()


def join_notes(*notes: str | None) -> str | None:
    """Join non-empty prose notes with a single space, preserving order and duplicates."""
    kept = [n for n in notes if n]
    return " ".join(kept) if kept else None


def join_unique_notes(*notes: str | None) -> str | None:
    """Join distinct non-empty prose notes with a single space, preserving first-seen order."""
    kept = list(dict.fromkeys(n for n in notes if n))
    return " ".join(kept) if kept else None
