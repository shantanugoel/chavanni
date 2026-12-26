"""What the parsers for US brokers' files share."""

from __future__ import annotations

from decimal import Decimal

from chavanni.core.ingest.models import ParsedInstrument


def norm_heading(val: object) -> str:
    return " ".join(str(val or "").strip().casefold().split())


def decimal_text(val: Decimal) -> str:
    q = val.normalize()
    s = format(q, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def us_share(symbol: str) -> ParsedInstrument:
    sym = symbol.strip().upper()
    return ParsedInstrument(
        instrument_key=f"EQUITY:{sym}",
        kind="equity",
        isin=None,
        amfi_code=None,
        ticker=sym,
        exchange=None,
        name=sym,
        currency="USD",
        metadata={"indian_listed": False},
    )
