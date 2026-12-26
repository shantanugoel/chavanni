"""Shared instrument-kind decision for broker tradebooks and column-mapped files (issue #40)."""

from __future__ import annotations

import re

from chavanni.core.ledger.disclosure_rows import (
    is_government_security_isin,
    isin_security_kind,
    valid_isin,
)
from chavanni.core.ledger.models import is_etf_instrument, is_fund_isin
from chavanni.core.sgb import tranche_for_isin

_SGB_NAME_RE = re.compile(r"^\s*(?:sgb|sovereign\s+gold\s+bond)\b", re.IGNORECASE)


def kind_for_isin(kind: str, isin: str | None) -> str:
    """The kind a person or their file gave, corrected to `sgb` when the ISIN is a gold bond's."""
    if kind in ("equity", "etf", "mutual_fund", "custom") and tranche_for_isin(isin) is not None:
        return "sgb"
    return kind


def is_mislabelled_gold_bond(
    kind: str, isin: str | None, name: str | None, ticker: str | None
) -> bool:
    """An ordinary government bond saved as `sgb`, as CDSL and CAS imports once did."""
    text = f"{name or ''} {ticker or ''}".upper()
    return (
        kind == "sgb"
        and is_government_security_isin(isin)
        and tranche_for_isin(isin) is None
        and "GOLD" not in text
        and "SGB" not in text
    )


def sgb_instrument(
    isin: str | None,
    name: str | None,
    ticker: str | None,
    existing_kind: str | None = None,
) -> bool:
    if existing_kind == "sgb":
        return True
    code = valid_isin(isin)
    if code and tranche_for_isin(code) is not None:
        return True
    if (ticker or "").strip().upper().startswith("SGB"):
        return True
    return bool(_SGB_NAME_RE.match(name or ""))


def instrument_kind_for_row(
    *,
    isin: str | None = None,
    name: str | None = None,
    ticker: str | None = None,
    file_kind: str | None = None,
    segment: str | None = None,
    existing_kind: str | None = None,
    category: str | None = None,
    sub_category: str | None = None,
) -> tuple[str, str | None]:
    """Return (instrument kind, refusal reason for the chosen file kind).

    One function owns the rules for both the Zerodha tradebook parser (`file_kind=None`) and
    column-mapped files (`file_kind` "shares_etf" or "mutual_fund"). ETFs are recognised with
    `is_etf_instrument`, gold bonds with `tranche_for_isin`/SGB names, and other ISINs with
    `isin_security_kind`, mirroring the Zerodha parser's fallback rules.
    """
    code = valid_isin(isin)
    sgb = sgb_instrument(code, name, ticker, existing_kind)
    etf = bool(
        existing_kind == "etf"
        or is_etf_instrument(
            kind="mutual_fund",
            name=name,
            ticker=ticker,
            category=category,
            sub_category=sub_category,
            isin=code,
        )
    )
    if file_kind is None:
        if segment == "MF":
            return ("etf" if etf else "mutual_fund"), None
        if sgb:
            return "sgb", None
        if existing_kind == "etf" or is_etf_instrument(
            kind="equity",
            name=name,
            ticker=ticker,
            category=category,
            sub_category=sub_category,
            isin=code,
        ):
            return "etf", None
        return "equity", None

    if file_kind == "mutual_fund":
        if sgb:
            return "", "is a sovereign gold bond, not a mutual fund or ETF"
        if existing_kind in ("equity", "sgb"):
            return "", "is not a mutual fund or ETF"
        if code:
            security_kind = isin_security_kind(code)
            if not is_fund_isin(code) or security_kind != "not_share":
                return "", "is not a mutual fund or ETF ISIN"
            return ("etf" if etf else "mutual_fund"), None
        return ("etf" if etf else "mutual_fund"), None

    if file_kind == "shares_etf":
        if sgb:
            return "sgb", None
        if code:
            if etf:
                return "etf", None
            if is_fund_isin(code):
                return "", "is an ordinary mutual fund, not a share or ETF"
            # Shares, trusts (REIT/InvIT), bonds/debentures and foreign ISINs follow the
            # Zerodha tradebook's fallback rule: a listed share entry.
            return "equity", None
        if existing_kind == "mutual_fund":
            return "", "is an ordinary mutual fund, not a share or ETF"
        if etf:
            return "etf", None
        return "equity", None

    # A mapped file always passes one of the two kinds above; fall back like Zerodha.
    if sgb:
        return "sgb", None
    return ("etf" if etf else "equity"), None


__all__ = [
    "instrument_kind_for_row",
    "is_mislabelled_gold_bond",
    "kind_for_isin",
    "sgb_instrument",
]
