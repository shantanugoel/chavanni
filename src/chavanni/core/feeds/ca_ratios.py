"""Split and bonus ratios: exchange purpose text, price jumps and unit mismatches."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction

ZERO = Decimal("0")

# People also enter a bonus or split by the day it was credited. A company never repeats one with
# the same ratio this soon.
SAME_ACTION_DAYS = 45

# Same-ISIN price ratios strictly outside NSE/BSE ±20% daily circuit limits so ordinary market
# moves never trigger an inferred split or bonus.
PRICE_INFERENCE_RATIOS: tuple[tuple[int, int], ...] = (
    # Forward splits / bonuses (multiplier >= 1.5x, i.e. >= 33.3% overnight price drop)
    (3, 2),
    (2, 1),
    (5, 2),
    (3, 1),
    (4, 1),
    (5, 1),
    (10, 1),
    (20, 1),
    # Reverse consolidations (multiplier <= 0.5x, i.e. >= 100% overnight price jump)
    (1, 2),
    (1, 5),
    (1, 10),
)

# Additional smaller ratios allowed ONLY when corroborated by a new ISIN on the same BSE scrip.
# Tighter tolerance (3%) keeps 5:4 (1.25x) and 4:3 (1.333x) strictly disjoint.
CORROBORATED_SMALL_RATIOS: tuple[tuple[int, int], ...] = (
    (5, 4),
    (4, 3),
)

PRICE_INFERENCE_TOLERANCE = Decimal("0.06")
CORROBORATED_SMALL_TOLERANCE = Decimal("0.03")
MIN_PREV_CLOSE = Decimal("1.00")
MIN_CLOSE_PRICE = Decimal("0.50")

# Reconcile unit-mismatch ratios (units have no market volatility, so 0.5% tolerance is tight).
UNIT_HINT_RATIOS: tuple[tuple[int, int], ...] = (
    (11, 10),
    (6, 5),
    (5, 4),
    (4, 3),
    (3, 2),
    (2, 1),
    (5, 2),
    (3, 1),
    (4, 1),
    (5, 1),
    (10, 1),
    (20, 1),
    # Reciprocals (consolidation or reverse mismatch)
    (1, 2),
    (1, 3),
    (1, 4),
    (1, 5),
    (1, 10),
    (2, 3),
    (2, 5),
    (3, 4),
    (4, 5),
)
UNIT_HINT_TOLERANCE = Decimal("0.005")


@dataclass(frozen=True, slots=True)
class CleanRatioMatch:
    num: int
    den: int
    multiplier: Decimal
    label: str
    relative_error: Decimal

    @property
    def is_forward(self) -> bool:
        return self.num > self.den

    @property
    def bonus_ratio(self) -> tuple[int, int] | None:
        """Equivalent bonus ratio (new:held) when multiplier > 1, else None."""
        if self.num <= self.den:
            return None
        return (self.num - self.den, self.den)


def _format_multiplier(num: int, den: int) -> str:
    if den == 1:
        return f"{num}×"
    if num == 1:
        return f"1/{den}×"
    return f"{num}/{den}×"


def match_price_ratio(
    prev_close: Decimal | None,
    close_price: Decimal | None,
    *,
    corroborated_new_isin: bool = False,
) -> CleanRatioMatch | None:
    """Match an overnight `prev_close / close_price` jump to a clean corporate-action ratio.

    Returns `None` if prices are below floor, outside tolerance, or ambiguous between two ratios.
    """
    if prev_close is None or close_price is None:
        return None
    if prev_close < MIN_PREV_CLOSE or close_price < MIN_CLOSE_PRICE:
        return None
    observed = prev_close / close_price
    if observed <= ZERO:
        return None

    candidates: list[tuple[int, int, Decimal]] = [
        (n, d, PRICE_INFERENCE_TOLERANCE) for n, d in PRICE_INFERENCE_RATIOS
    ]
    if corroborated_new_isin:
        candidates.extend(
            (n, d, CORROBORATED_SMALL_TOLERANCE) for n, d in CORROBORATED_SMALL_RATIOS
        )

    matches: list[CleanRatioMatch] = []
    for num, den, tol in candidates:
        mult = Decimal(num) / Decimal(den)
        rel_err = abs(observed - mult) / mult
        if rel_err <= tol:
            matches.append(
                CleanRatioMatch(
                    num=num,
                    den=den,
                    multiplier=mult,
                    label=f"{num}:{den}",
                    relative_error=rel_err,
                )
            )
    if len(matches) != 1:
        return None
    return matches[0]


def match_clean_unit_ratio(
    reported_units: Decimal,
    computed_units: Decimal,
) -> CleanRatioMatch | None:
    """Match `reported_units / computed_units` against clean corporate-action unit ratios (0.5%)."""
    if reported_units <= ZERO or computed_units <= ZERO:
        return None
    observed = reported_units / computed_units
    matches: list[CleanRatioMatch] = []
    for num, den in UNIT_HINT_RATIOS:
        mult = Decimal(num) / Decimal(den)
        rel_err = abs(observed - mult) / mult
        if rel_err <= UNIT_HINT_TOLERANCE:
            matches.append(
                CleanRatioMatch(
                    num=num,
                    den=den,
                    multiplier=mult,
                    label=f"{num}:{den}",
                    relative_error=rel_err,
                )
            )
    if not matches:
        return None
    matches.sort(key=lambda m: m.relative_error)
    return matches[0]


def _format_plain_decimal(val: Decimal) -> str:
    s = format(val, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def format_reconcile_ratio_hint(
    reported_units: Decimal,
    computed_units: Decimal,
    match: CleanRatioMatch,
) -> str:
    """Human-readable read-only Reconcile hint for a clean equity/ETF unit ratio mismatch."""
    rep_txt = _format_plain_decimal(reported_units)
    cmp_txt = _format_plain_decimal(computed_units)
    mult_txt = _format_multiplier(match.num, match.den)
    if match.is_forward:
        b_num, b_den = match.num - match.den, match.den
        action_desc = f"a {match.num}:{match.den} split or {b_num}:{b_den} bonus"
    else:
        action_desc = f"a {match.num}:{match.den} consolidation (reverse split)"
    return (
        f"Statement units are {mult_txt} ledger units ({rep_txt} vs {cmp_txt}) — "
        f"matches {action_desc}. Check Corporate Actions on this holding."
    )


# Strict official NSE purpose parsers (zero silent guessing).
_BONUS_RATIO_RE = re.compile(r"\bBONUS\s*(\d+)\s*:\s*(\d+)\b", re.IGNORECASE)
# A ratio beside DEBENTURES is a debt issue, not new shares (#598).
_DEBENTURE_RE = re.compile(r"\bDEBENTURES?\b", re.IGNORECASE)
_FV_SPLIT_RE = re.compile(
    r"\b(?:FV\s*SPLT|(?:FACE\s+VALUE\s+SPLIT(?:\s*\(SUB-?DIVISION\))?|SUB[-\s]?DIVISION|"
    r"CONSOLIDATION)\b)"
    r".*?(?:FRM|FROM)\s*(?:RS\.?|RE\.?|INR)?\s*(\d+(?:\.\d+)?)\s*/?-?"
    r"(?:\s*(?:PER\s+SHARE|EACH))?\s*TO\s*(?:RS\.?|RE\.?|INR)?\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
# "CNSLDATNRE1 TO RS10": shares with a face value of ₹1 become shares of ₹10.
_CONSOLIDATION_RE = re.compile(
    r"\bCNSLDATN\s*(?:FRM|FROM)?\s*(?:RS|RE)\.?\s*(\d+(?:\.\d+)?)\s*/?-?"
    r"\s*TO\s*(?:RS|RE)\.?\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)

@dataclass(frozen=True, slots=True)
class ParsedNsePurpose:
    split_ratio: tuple[str, str] | None = None
    bonus_ratio: tuple[str, str] | None = None
    unparseable: bool = False


def _reduce_ratio(num_val: Decimal, den_val: Decimal) -> tuple[str, str] | None:
    if num_val <= ZERO or den_val <= ZERO or num_val == den_val:
        return None
    f = Fraction(num_val) / Fraction(den_val)
    if f <= 0:
        return None
    return str(f.numerator), str(f.denominator)


def parse_nse_purpose(purpose: str, *, event_category: str) -> ParsedNsePurpose:
    """Strictly parse official NSE `bc` split/bonus ratios. Anything ambiguous -> unparseable."""
    text = " ".join((purpose or "").split())
    split_ratio: tuple[str, str] | None = None
    bonus_ratio: tuple[str, str] | None = None

    bm = _BONUS_RATIO_RE.search(text)
    if bm and _DEBENTURE_RE.search(text) is None:
        try:
            b_num = Decimal(bm.group(1))
            b_den = Decimal(bm.group(2))
            if b_num > ZERO and b_den > ZERO:
                f = Fraction(b_num) / Fraction(b_den)
                bonus_ratio = (str(f.numerator), str(f.denominator))
        except (InvalidOperation, ZeroDivisionError):
            bonus_ratio = None

    sm = _FV_SPLIT_RE.search(text) or _CONSOLIDATION_RE.search(text)
    if sm:
        try:
            old_fv = Decimal(sm.group(1))
            new_fv = Decimal(sm.group(2))
            split_ratio = _reduce_ratio(old_fv, new_fv)
            if new_fv <= old_fv and re.search(r"CNSLDATN|CONSOLIDATION", text, re.IGNORECASE):
                split_ratio = None  # a consolidation can't lower the face value; don't guess
        except (InvalidOperation, ZeroDivisionError):
            split_ratio = None

    if event_category == "split_and_bonus":
        if split_ratio is None or bonus_ratio is None:
            return ParsedNsePurpose(split_ratio=split_ratio, bonus_ratio=bonus_ratio, unparseable=True)
        return ParsedNsePurpose(split_ratio=split_ratio, bonus_ratio=bonus_ratio, unparseable=False)
    if event_category == "split":
        if split_ratio is None:
            return ParsedNsePurpose(unparseable=True)
        return ParsedNsePurpose(split_ratio=split_ratio, unparseable=False)
    if event_category == "bonus":
        if bonus_ratio is None:
            return ParsedNsePurpose(unparseable=True)
        return ParsedNsePurpose(bonus_ratio=bonus_ratio, unparseable=False)
    return ParsedNsePurpose(unparseable=True)
