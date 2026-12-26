"""What one listed mutual-fund disclosure row is (issue #19).

One pure function, used by the portfolio sync's sector backfill, look-through companies, the
single-stock list and the overlap matrix, decides a listed row's kind:

- Indian ISIN: `INE…` / `IN9…` with security type `01` is a share; `INE…` with `23` (InvIT) or
  `25` (REIT) is a trust unit; `INF…` is fund units and never a share, whatever characters 8-9
  say; every other Indian ISIN is not a share.
- Foreign ISIN: a share unless the row's name or section says it is something else (debt, bond,
  note, treasury, bill, fund, ETF, units, certificate of deposit, etc.) or its published industry
  says it is a fund ("Overseas Mutual Fund"). A mixed heading such as
  "Foreign Securities and /or overseas ETF" does not turn a named company such as Alphabet into a
  fund.
- No ISIN, or a fund house's own code that fails the ISIN check digit: a cash-like name is cash and
  a metal name ("Silver 999 1kg bar") is metal whatever the section, and a row under a TREPS or repo heading
  is cash whatever its name; otherwise it is a share only when the
  section says equity or shares; an explicitly named debt/fund/trust row is a listed non-share;
  anything else is unidentified, and its weight goes to the uncovered part, never to a company.
- A negative weight (payable, short position) is always a listed non-share with its sign, never a
  company.
"""

from __future__ import annotations

import re
from decimal import Decimal

_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{10}$")
# RBI numbers central (00) and state (10 onwards) securities as `IN`, issuer, four-digit year, serial
# and check digit: IN0020220029, IN2220220106, and IN002026Y261 for a Treasury bill.
_GOVERNMENT_ISIN_RE = re.compile(r"^IN[0-8][0-9](?:19|20)[0-9]{2}[0-9A-Z][0-9]{3}$")
_CASH_LIKE_RE = re.compile(
    r"\b(?:cash|receivables?|payables?|treps|repos?|cblo|margin|net\s+current\s+assets?|"
    r"derivatives?|futures?)\b",
    re.IGNORECASE,
)
_NON_SHARE_RE = re.compile(
    r"\b(?:debt|bonds?|notes?|treasury|bills?|funds?|etfs?|units?|"
    r"certificates?\s+of\s+deposit|commercial\s+papers?|"
    r"government\s+securit(?:y|ies)|g-?secs?|gilts?|reits?|invits?|"
    r"gold|silver|debentures?|ncds?|margin|derivatives?|futures?|options?|swaps?)\b",
    re.IGNORECASE,
)
_EQUITY_SECTION_RE = re.compile(r"\b(?:equity|equities|shares?)\b", re.IGNORECASE)
# In the name of a foreign security "gold" alone proves nothing: Royal Gold is a company.
_FOREIGN_NAME_NON_SHARE_RE = re.compile(
    r"\b(?:debt|bonds?|notes?|treasury|bills?|funds?|etfs?|etcs?|units?|"
    r"certificates?\s+of\s+deposit|commercial\s+papers?|government\s+securit(?:y|ies)|gilts?|"
    r"reits?|debentures?|margin|derivatives?|futures|options|"
    r"ishares|proshares|spdr|xtrackers|ucits|sicav|isf|jpmorgan\s+f-\w+|"
    r"physical\s+(?:gold|silver)|(?:gold|silver)\s+(?:shares|trust|bullion))\b",
    re.IGNORECASE,
)
# A name that is only metal words plus purity, size or place: "SILVER PHYSICAL -PURITY 999".
_METAL_NAME_RE = re.compile(
    r"^\W*(?:\([a-z]\)\s*)?(?:physical\s+)?(?:gold|silver)\b"
    r"(?=\W*(?:$|\d|physical|purity|bars?\b|bullion|commodity|mini\b|fine?n+ess|finn?ese|etcd)|\s*-\s*\w+\W*$)",
    re.IGNORECASE,
)
_REPO_RE = re.compile(r"\b(?:treps|repos?|cblo|tri-?party)\b", re.IGNORECASE)
_FUND_INDUSTRY_RE = re.compile(
    r"\b(?:mutual\s+funds?|exchange\s+traded\s+funds?|etfs?)\b", re.IGNORECASE
)
_MIXED_SECURITIES_ETF_RE = re.compile(
    r"foreign\s+securit(?:y|ies).*etf|overseas.*foreign\s+securities", re.IGNORECASE
)


def _check_digit_ok(code: str) -> bool:
    """The ISO 6166 check digit (Luhn over the code with letters as 10-35)."""
    digits = "".join(str(int(ch, 36)) for ch in code)
    total = 0
    for pos, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if pos % 2 else 1)
        total += n // 10 + n % 10
    return total % 10 == 0


def valid_isin(isin: str | None) -> str | None:
    """The ISIN, or None when the text is not one.

    Fund houses put their own codes in the ISIN column ("IDIA00190068" for gold bars,
    "GSECREPO1222" for a repo). They look like foreign ISINs but fail the check digit.
    """
    code = (isin or "").strip().upper()
    if not _ISIN_RE.fullmatch(code):
        return None
    if not code.startswith("IN") and not _check_digit_ok(code):
        return None
    return code


def isin_security_kind(isin: str | None) -> str:
    """Classify an ISIN: share | trust | not_share | foreign | missing."""
    code = valid_isin(isin)
    if code is None:
        return "missing"
    if not code.startswith("IN"):
        return "foreign"
    if code.startswith("INF"):
        return "not_share"
    security_type = code[7:9]
    if (code.startswith("INE") or code.startswith("IN9")) and security_type == "01":
        return "share"
    if code.startswith("INE") and security_type in ("23", "25"):
        return "trust"
    return "not_share"


def is_government_security_isin(isin: str | None) -> bool:
    """A central or state government bond or Treasury bill. Gold bonds are numbered the same way."""
    return _GOVERNMENT_ISIN_RE.fullmatch((isin or "").strip().upper()) is not None


def _section_says_equity(section: str) -> bool:
    return bool(_EQUITY_SECTION_RE.search(section or ""))


def classify_listed_row(
    isin: str | None,
    name: str | None,
    section: str | None,
    weight: Decimal | None = None,
    *,
    industry: str | None = None,
) -> str:
    """Return 'share', 'trust', 'not_share' or 'unidentified' for one disclosure row."""
    if weight is not None and weight < Decimal("0"):
        return "not_share"
    row_name = name or ""
    sec = section or ""
    kind = isin_security_kind(isin)
    if kind == "share":
        return "share"
    if kind == "trust":
        return "trust"
    if kind == "not_share":
        return "not_share"
    if _FUND_INDUSTRY_RE.search(industry or ""):
        return "not_share"
    if kind == "foreign":
        # One house code in ten passes the check digit by chance, so the name and heading count too.
        if any(
            (
                _FOREIGN_NAME_NON_SHARE_RE.search(row_name),
                _METAL_NAME_RE.search(row_name),
                _REPO_RE.search(row_name),
                _REPO_RE.search(sec),
            )
        ):
            return "not_share"
        if _NON_SHARE_RE.search(sec) and not _section_says_equity(sec):
            if not _MIXED_SECURITIES_ETF_RE.search(sec):
                return "not_share"
        return "share"
    # No readable ISIN.
    if _CASH_LIKE_RE.search(row_name) or _METAL_NAME_RE.search(row_name):
        return "not_share"
    if _section_says_equity(sec):
        return "share"
    if (
        _NON_SHARE_RE.search(row_name)
        or _NON_SHARE_RE.search(sec)
        or _REPO_RE.search(sec)
    ):
        return "not_share"
    return "unidentified"
