"""VRO-grade Look-through portfolio analysis, SEBI Feb-2026 MF overlap, and Plan Audit.

Issue #19 adds one look-through coverage base:
- the base is every share, ETF and mutual fund holding in scope at market value (SGB, EPF, PPF,
  bonds and other assets are outside it);
- direct company shares are covered; an equity ETF/fund with a current, trusted disclosure is
  covered at full market value and split into its disclosed company shares plus its "not in
  shares" part (cash/debt); anything else stays in the base as uncovered with a reason;
- companies are combined by ISIN across direct holdings, ETFs and funds; a disclosure row without
  an ISIN stays on its own row and is never merged by name;
- an unpriced holding is listed as uncovered with `price_missing` (value unknown, never zero) and
  uses the data-quality model from #17.
"""

from __future__ import annotations

import calendar
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

from chavanni.core.config import DEFAULT_STALENESS_DAYS
from chavanni.core.ledger.engine import (
    compute_holdings,
    replay_lots,
    scheme_class_on,
)
from chavanni.core.ledger.models import (
    HUNDRED,
    ZERO,
    HoldingSummary,
    Ledger,
    MfHoldingRow,
    ReplayResult,
    classify_asset_label,
)
from chavanni.core.ledger.quality import (
    DISCLOSURE_INVALID,
    DISCLOSURE_STALE,
    NO_DISCLOSURE,
    NOT_EQUITY,
    PRICE_MISSING,
    UNKNOWN_CLASS,
    Quality,
    QualityReason,
    figure_quality,
    make_reason,
    quality_payload,
    reason_label,
)

CENT = Decimal("0.01")
TENTH = Decimal("0.1")
# Individual disclosure weights are rounded (usually to 2-4 decimals); allow half a percentage
# point of drift across all rows before calling a disclosure untrustworthy.
WEIGHT_ROUNDING_TOLERANCE = Decimal("0.5")

BASE_DESCRIPTION = (
    "Base: all shares, ETFs and mutual funds in this scope at market value. "
    "SGB, EPF, PPF, bonds and other assets are not in this base."
)
COVERAGE_DESCRIPTION = (
    "Covered = direct company shares plus ETFs/funds classed as equity with a current, trusted "
    "disclosure; a covered fund counts at full market value, split into its disclosed company "
    "shares and its 'not in shares' part (cash, debt or other). Uncovered = no disclosure, "
    "disclosure too old, untrustworthy weights, unknown class, not equity, or no price."
)
STOCK_PCT_BASE = (
    "look-through company exposure (all real companies held directly or through funds/ETFs; "
    "each covered fund's not-in-shares cash/debt is excluded)"
)

_BASE_KINDS = frozenset({"equity", "etf", "mutual_fund"})
_REIT_RE = re.compile(r"\b(?:reits?|real\s+estate\s+investment\s+trust)\b", re.IGNORECASE)
_INVIT_RE = re.compile(r"\b(?:invits?|infrastructure\s+investment\s+trust)\b", re.IGNORECASE)
_BOND_RE = re.compile(r"\b(?:bonds?|debentures?|ncds?)\b", re.IGNORECASE)
_DEBT_WORDS = (
    "debt",
    "gilt",
    "liquid",
    "overnight",
    "money market",
    "bond",
    "credit risk",
    "banking and psu",
    "duration",
    "fixed maturity",
    "target maturity",
    "income/debt",
)
_HYBRID_WORDS = (
    "hybrid",
    "balanced",
    "arbitrage",
    "multi asset",
    "asset allocation",
    "life cycle",
    "solution oriented",
    "retirement",
    "children",
)


@dataclass(frozen=True, slots=True)
class UnderlyingExposure:
    isin: str | None
    name: str
    sector: str
    market_cap: str
    direct_value: Decimal
    fund_value: Decimal
    total_value: Decimal
    direct_pct: Decimal
    fund_pct: Decimal
    total_pct: Decimal
    via_names: tuple[str, ...]
    no_isin: bool = False
    note: str | None = None


@dataclass(frozen=True, slots=True)
class UncoveredHolding:
    instrument_id: int
    name: str
    isin: str | None
    kind: str
    asset_class: str
    value: Decimal | None
    reason_code: str
    reason_label: str
    reason_detail: str | None = None
    disclosure_month: str | None = None


@dataclass(frozen=True, slots=True)
class FundLookThrough:
    instrument_id: int
    name: str
    isin: str | None
    kind: str
    asset_class: str
    asset_class_source: str
    market_value: Decimal | None
    status: str  # covered | uncovered
    reason_code: str | None = None
    reason_label: str | None = None
    reason_detail: str | None = None
    disclosure_month: str | None = None
    disclosure_source: str | None = None
    equity_weight_pct: Decimal | None = None
    not_in_shares_weight_pct: Decimal | None = None
    not_in_shares_value: Decimal | None = None
    stocks_count: int = 0


@dataclass(frozen=True, slots=True)
class OverlapCell:
    scheme_a_id: int
    scheme_a_name: str
    scheme_b_id: int
    scheme_b_name: str
    overlap_pct: Decimal
    common_stocks: int


@dataclass(frozen=True, slots=True)
class BreakdownSlice:
    label: str
    value: Decimal
    pct: Decimal


@dataclass(frozen=True, slots=True)
class PlanAuditRow:
    instrument_id: int
    scheme_name: str
    isin: str | None
    plan_type: str
    market_value: Decimal
    ter: Decimal | None
    estimated_annual_drag: Decimal | None


@dataclass(frozen=True, slots=True)
class LookThroughReport:
    total_value: Decimal | None
    covered_value: Decimal
    uncovered_value: Decimal
    coverage_pct: Decimal | None
    not_in_shares_value: Decimal
    base_description: str
    coverage_description: str
    stock_pct_base: str
    coverage_quality: Quality
    effective_stocks: Decimal | None
    top_10_concentration_pct: Decimal | None
    underlying_stocks: list[UnderlyingExposure]
    funds: list[FundLookThrough]
    uncovered_holdings: list[UncoveredHolding]
    overlap_matrix: list[OverlapCell]
    asset_allocation: list[BreakdownSlice]
    sector_allocation: list[BreakdownSlice]
    market_cap_allocation: list[BreakdownSlice]
    plan_audit: list[PlanAuditRow]
    regular_plan_value: Decimal
    estimated_annual_commission_drag: Decimal


@dataclass(slots=True)
class _ExposureAcc:
    key: tuple[object, ...]
    isin: str | None
    name: str
    sector: str | None = None
    market_cap: str | None = None
    direct_value: Decimal = ZERO
    fund_value: Decimal = ZERO
    via_names: set[str] = field(default_factory=set)
    no_isin: bool = False
    note: str | None = None


@dataclass(slots=True)
class _BaseAnalysis:
    total_value: Decimal | None
    covered_value: Decimal
    uncovered_value: Decimal
    not_in_shares_value: Decimal
    base_holding_count: int
    funds: list[FundLookThrough]
    uncovered: list[UncoveredHolding]
    exposures: dict[tuple[object, ...], _ExposureAcc]


def overlap(a: list[MfHoldingRow], b: list[MfHoldingRow]) -> tuple[Decimal, int]:
    """SEBI Feb-2026 mutual fund overlap formula: Σ min(wA_i, wB_i), excluding hedged equity."""
    with localcontext() as ctx:
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        wa: dict[str, Decimal] = defaultdict(Decimal)
        for r in a:
            isin = (r.holding_isin or "").strip().upper()
            # A row without an ISIN is never matched by name, and a non-company position is not
            # part of the SEBI company-overlap formula.
            if not isin or r.is_hedged or r.asset_type != "equity":
                continue
            if not _disclosure_row_is_company(r):
                continue
            wa[isin] += r.weight
        wb: dict[str, Decimal] = defaultdict(Decimal)
        for r in b:
            isin = (r.holding_isin or "").strip().upper()
            if not isin or r.is_hedged or r.asset_type != "equity":
                continue
            if not _disclosure_row_is_company(r):
                continue
            wb[isin] += r.weight
        common = set(wa.keys()) & set(wb.keys())
        total = sum((min(wa[k], wb[k]) for k in common), ZERO)
        return min(HUNDRED, total).quantize(Decimal("0.1")), len(common)


def effective_stocks(weights_fraction: list[Decimal]) -> Decimal | None:
    """Herfindahl inverse: 1 / Σ w_i^2 where Σ w_i = 1."""
    with localcontext() as ctx:
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        clean = [w for w in weights_fraction if w > ZERO]
        if not clean:
            return None
        s = sum(clean, ZERO)
        if s <= ZERO:
            return None
        norm = [w / s for w in clean]
        denom = sum((w * w for w in norm), ZERO)
        if denom <= ZERO:
            return None
        return (Decimal("1") / denom).quantize(Decimal("0.1"))


def _latest_month_rows(rows: list[MfHoldingRow]) -> list[MfHoldingRow]:
    if not rows:
        return []
    latest_month = max(r.month for r in rows)
    in_month = [r for r in rows if r.month == latest_month]
    sources = sorted({r.source for r in in_month})
    if len(sources) <= 1:
        return in_month
    # Pick a single preferred source deterministically so multiple feeds in one month never double-count
    chosen_source = sources[0]
    return [r for r in in_month if r.source == chosen_source]


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _pct(value: Decimal) -> Decimal:
    return value.quantize(TENTH, rounding=ROUND_HALF_UP)


def _clean_meta(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned or cleaned == "Unclassified":
        return None
    return cleaned


def _is_reit_or_invit(name: str | None, ticker: str | None = None) -> bool:
    text = f"{name or ''} {ticker or ''}"
    return bool(_REIT_RE.search(text) or _INVIT_RE.search(text))


def _is_bond_like(name: str | None, ticker: str | None = None) -> bool:
    return bool(_BOND_RE.search(f"{name or ''} {ticker or ''}"))


def _is_company_share(h: HoldingSummary) -> bool:
    if h.kind != "equity":
        return False
    if _is_reit_or_invit(h.name, h.ticker) or _is_bond_like(h.name, h.ticker):
        return False
    if h.isin and h.isin.strip().upper().startswith("IN002"):
        return False
    return True


def _direct_non_company_class(h: HoldingSummary) -> str:
    if _is_reit_or_invit(h.name, h.ticker):
        return "reit / invit"
    if _is_bond_like(h.name, h.ticker) or (h.isin and h.isin.strip().upper().startswith("IN002")):
        return "bond"
    return "other"


def _heading_family(category: str | None, sub_category: str | None) -> str | None:
    heading = f"{category or ''} {sub_category or ''}".strip().lower()
    if not heading:
        return None
    if "gold" in heading or "silver" in heading:
        return "gold"
    if any(word in heading for word in _DEBT_WORDS):
        return "debt"
    if any(word in heading for word in _HYBRID_WORDS):
        return "hybrid"
    if "fund of funds" in heading or "fof" in heading:
        return "fund of funds"
    if "overseas" in heading or "international" in heading:
        return "overseas"
    if "equity" in heading or "index" in heading or "etf" in heading:
        return "equity"
    return "other"


def _fund_asset_class(ledger: Ledger, h: HoldingSummary) -> tuple[str, str, str | None]:
    """(asset_class, source, detail) using the one fund classifier and its AMFI category.

    Never reads words from the instrument name here: `scheme_class_on` does that once, inside the
    fund classifier (PR #117), and the AMFI heading separates gold/debt/hybrid/other.
    """
    cls = scheme_class_on(ledger, h.instrument_id, ledger.as_of)
    family = _heading_family(h.category, h.sub_category)
    if cls.basis == "equity_oriented" and not cls.guessed:
        return "equity", cls.source, None
    if cls.guessed:
        if family in ("gold", "debt", "hybrid"):
            return (
                family,
                cls.source,
                f"{family.title()} by its AMFI category; the tax class is a guess, but this category is not equity.",
            )
        return (
            "unknown",
            cls.source,
            "The fund classifier could not settle this fund's asset class from its AMFI category.",
        )
    if family in ("gold", "debt", "hybrid", "fund of funds", "overseas"):
        return (
            family,
            cls.source,
            f"{family.title()} by the fund classifier and its AMFI category; not counted as equity.",
        )
    return (
        "other",
        cls.source,
        "Not an equity fund by the fund classifier and its AMFI category; not counted as equity.",
    )


def _disclosure_row_is_company(row: MfHoldingRow) -> bool:
    if _is_reit_or_invit(row.holding_name) or _is_bond_like(row.holding_name):
        return False
    isin = (row.holding_isin or "").strip().upper()
    if isin and not isin.startswith("INE"):
        return False
    return True


def _month_end(month: str) -> date | None:
    try:
        year_s, month_s = str(month).strip().split("-")[:2]
        year, mon = int(year_s), int(month_s)
        if year < 1900 or mon < 1 or mon > 12:
            return None
        return date(year, mon, calendar.monthrange(year, mon)[1])
    except (ValueError, TypeError):
        return None


def _disclosure_stale_limit(staleness_days: Mapping[str, int] | None) -> int:
    if staleness_days and "mf_portfolios" in staleness_days:
        return max(1, int(staleness_days["mf_portfolios"]))
    return max(1, int(DEFAULT_STALENESS_DAYS.get("mf_portfolios", 40)))


def _allocate_cents(value: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split a cent-quantized fund value across weights summing to 100; last slice keeps the remainder."""
    if not weights:
        return []
    if len(weights) == 1:
        return [value]
    out: list[Decimal] = []
    allocated = ZERO
    for w in weights[:-1]:
        part = (value * w / HUNDRED).quantize(CENT, rounding=ROUND_HALF_UP)
        out.append(part)
        allocated += part
    out.append(value - allocated)
    return out


def _make_uncovered(
    h: HoldingSummary,
    value: Decimal | None,
    reason_code: str,
    *,
    asset_class: str,
    detail: str | None = None,
    disclosure_month: str | None = None,
) -> UncoveredHolding:
    return UncoveredHolding(
        instrument_id=h.instrument_id,
        name=h.name,
        isin=h.isin,
        kind=h.kind,
        asset_class=asset_class,
        value=value,
        reason_code=reason_code,
        reason_label=reason_label(reason_code),
        reason_detail=detail,
        disclosure_month=disclosure_month,
    )


def _make_fund(
    h: HoldingSummary,
    *,
    asset_class: str,
    source: str,
    value: Decimal | None,
    status: str,
    reason_code: str | None = None,
    reason_detail: str | None = None,
    disclosure_month: str | None = None,
    disclosure_source: str | None = None,
    equity_weight_pct: Decimal | None = None,
    not_in_shares_weight_pct: Decimal | None = None,
    not_in_shares_value: Decimal | None = None,
    stocks_count: int = 0,
) -> FundLookThrough:
    return FundLookThrough(
        instrument_id=h.instrument_id,
        name=h.name,
        isin=h.isin,
        kind=h.kind,
        asset_class=asset_class,
        asset_class_source=source,
        market_value=value,
        status=status,
        reason_code=reason_code,
        reason_label=reason_label(reason_code) if reason_code else None,
        reason_detail=reason_detail,
        disclosure_month=disclosure_month,
        disclosure_source=disclosure_source,
        equity_weight_pct=equity_weight_pct,
        not_in_shares_weight_pct=not_in_shares_weight_pct,
        not_in_shares_value=not_in_shares_value,
        stocks_count=stocks_count,
    )


def _analyze_base(
    ledger: Ledger,
    holdings_list: list[HoldingSummary],
    *,
    staleness_days: Mapping[str, int] | None,
) -> _BaseAnalysis:
    funds: list[FundLookThrough] = []
    uncovered: list[UncoveredHolding] = []
    exposures: dict[tuple[object, ...], _ExposureAcc] = {}
    base_count = 0
    priced_total = ZERO
    has_priced = False
    covered_value = ZERO
    uncovered_value = ZERO
    not_in_shares_total = ZERO

    def _exposure(
        key: tuple[object, ...],
        *,
        isin: str | None,
        name: str,
        sector: str | None,
        market_cap: str | None,
        no_isin: bool = False,
        note: str | None = None,
        via: str | None = None,
    ) -> _ExposureAcc:
        acc = exposures.get(key)
        if acc is None:
            acc = _ExposureAcc(
                key=key,
                isin=isin,
                name=name,
                sector=_clean_meta(sector),
                market_cap=_clean_meta(market_cap),
                no_isin=no_isin,
                note=note,
            )
            exposures[key] = acc
        else:
            if acc.sector is None:
                acc.sector = _clean_meta(sector)
            if acc.market_cap is None:
                acc.market_cap = _clean_meta(market_cap)
            if note and not acc.note:
                acc.note = note
        if via:
            acc.via_names.add(via)
        return acc

    for h in holdings_list:
        if h.kind not in _BASE_KINDS:
            continue
        base_count += 1
        if h.market_value is None:
            if h.kind in ("etf", "mutual_fund"):
                asset_class, source, detail = _fund_asset_class(ledger, h)
                funds.append(
                    _make_fund(
                        h,
                        asset_class=asset_class,
                        source=source,
                        value=None,
                        status="uncovered",
                        reason_code=PRICE_MISSING,
                        reason_detail=None,
                    )
                )
            else:
                asset_class = "company" if _is_company_share(h) else _direct_non_company_class(h)
            uncovered.append(
                _make_uncovered(
                    h,
                    None,
                    PRICE_MISSING,
                    asset_class=asset_class,
                    detail=(
                        "No price is stored for this holding, so its market value is unknown and it "
                        "is not counted in the base total."
                    ),
                )
            )
            continue

        value = _money(h.market_value)
        priced_total += value
        has_priced = True

        if h.kind == "equity":
            if _is_company_share(h):
                covered_value += value
                isin_clean = h.isin.strip().upper() if h.isin and h.isin.strip() else None
                if isin_clean:
                    key: tuple[object, ...] = ("isin", isin_clean)
                    label_isin = isin_clean
                    no_isin = False
                    note = None
                else:
                    key = ("noisin", "direct", h.instrument_id)
                    label_isin = None
                    no_isin = True
                    note = "No ISIN; shown on its own row and not merged by name."
                acc = _exposure(
                    key,
                    isin=label_isin,
                    name=h.name,
                    sector=h.sector,
                    market_cap=h.market_cap,
                    no_isin=no_isin,
                    note=note,
                )
                acc.direct_value += value
                continue

            uncovered_value += value
            asset_class = _direct_non_company_class(h)
            detail = (
                "A REIT/InvIT unit or bond is not a company share for the single-stock warning or "
                "look-through equity."
                if asset_class != "other"
                else "This direct holding is not a company share."
            )
            uncovered.append(
                _make_uncovered(h, value, NOT_EQUITY, asset_class=asset_class, detail=detail)
            )
            continue

        # ETF or mutual fund.
        asset_class, source, cls_detail = _fund_asset_class(ledger, h)
        if asset_class != "equity":
            code = UNKNOWN_CLASS if asset_class == "unknown" else NOT_EQUITY
            detail = cls_detail
            funds.append(
                _make_fund(
                    h,
                    asset_class=asset_class,
                    source=source,
                    value=value,
                    status="uncovered",
                    reason_code=code,
                    reason_detail=detail,
                )
            )
            uncovered_value += value
            uncovered.append(
                _make_uncovered(h, value, code, asset_class=asset_class, detail=detail)
            )
            continue

        rows = _latest_month_rows(ledger.mf_holdings.get(h.instrument_id, []))
        if not rows:
            detail = (
                "No monthly portfolio disclosure is loaded for this fund or ETF, so its holdings "
                "cannot be looked through."
            )
            funds.append(
                _make_fund(
                    h,
                    asset_class=asset_class,
                    source=source,
                    value=value,
                    status="uncovered",
                    reason_code=NO_DISCLOSURE,
                    reason_detail=detail,
                )
            )
            uncovered_value += value
            uncovered.append(
                _make_uncovered(
                    h, value, NO_DISCLOSURE, asset_class=asset_class, detail=detail
                )
            )
            continue

        month = rows[0].month
        disclosure_source = rows[0].source
        month_end = _month_end(month)
        limit = _disclosure_stale_limit(staleness_days)
        if month_end is None:
            detail = f"The disclosure month '{month}' is not valid, so it cannot be trusted."
            funds.append(
                _make_fund(
                    h,
                    asset_class=asset_class,
                    source=source,
                    value=value,
                    status="uncovered",
                    reason_code=DISCLOSURE_INVALID,
                    reason_detail=detail,
                    disclosure_month=month,
                    disclosure_source=disclosure_source,
                )
            )
            uncovered_value += value
            uncovered.append(
                _make_uncovered(
                    h,
                    value,
                    DISCLOSURE_INVALID,
                    asset_class=asset_class,
                    detail=detail,
                    disclosure_month=month,
                )
            )
            continue
        age_days = max(0, (ledger.as_of - month_end).days)
        if age_days > limit:
            detail = (
                f"The latest disclosure is for {month}, older than the {limit}-day limit "
                f"({age_days} days old)."
            )
            funds.append(
                _make_fund(
                    h,
                    asset_class=asset_class,
                    source=source,
                    value=value,
                    status="uncovered",
                    reason_code=DISCLOSURE_STALE,
                    reason_detail=detail,
                    disclosure_month=month,
                    disclosure_source=disclosure_source,
                )
            )
            uncovered_value += value
            uncovered.append(
                _make_uncovered(
                    h,
                    value,
                    DISCLOSURE_STALE,
                    asset_class=asset_class,
                    detail=detail,
                    disclosure_month=month,
                )
            )
            continue

        bad_weight = False
        weight_sum = ZERO
        for r in rows:
            w = r.weight
            if not w.is_finite() or w < ZERO:
                bad_weight = True
                break
            weight_sum += w
        if bad_weight or weight_sum <= ZERO or weight_sum > HUNDRED + WEIGHT_ROUNDING_TOLERANCE:
            detail = (
                f"The disclosure weights add up to {weight_sum:.2f}%"
                if not bad_weight
                else "The disclosure has a negative or invalid weight."
            )
            if not bad_weight and weight_sum > HUNDRED + WEIGHT_ROUNDING_TOLERANCE:
                detail += ", above 100% beyond rounding, so it cannot be trusted."
            elif weight_sum <= ZERO:
                detail = "The disclosure weights add up to zero, so it cannot be trusted."
            funds.append(
                _make_fund(
                    h,
                    asset_class=asset_class,
                    source=source,
                    value=value,
                    status="uncovered",
                    reason_code=DISCLOSURE_INVALID,
                    reason_detail=detail,
                    disclosure_month=month,
                    disclosure_source=disclosure_source,
                )
            )
            uncovered_value += value
            uncovered.append(
                _make_uncovered(
                    h,
                    value,
                    DISCLOSURE_INVALID,
                    asset_class=asset_class,
                    detail=detail,
                    disclosure_month=month,
                )
            )
            continue

        # Equity rows that are real company holdings; hedged, debt, REIT/InvIT and fund units
        # stay in the fund's "not in shares" part instead of being spread over stocks.
        ordered_rows = sorted(
            rows,
            key=lambda r: (
                (r.holding_isin or "").strip().upper(),
                r.holding_name or "",
                str(r.weight),
                r.asset_type,
                1 if r.is_hedged else 0,
                r.source,
            ),
        )
        grouped_rows: dict[tuple[object, ...], dict[str, object]] = {}
        for idx, row in enumerate(ordered_rows):
            if row.is_hedged or row.asset_type != "equity" or row.weight <= ZERO:
                continue
            if not _disclosure_row_is_company(row):
                continue
            isin_clean = (row.holding_isin or "").strip().upper()
            if isin_clean:
                key = ("isin", isin_clean)
                no_isin = False
                note = None
            else:
                key = ("noisin", "fund", h.instrument_id, idx, row.holding_name)
                no_isin = True
                note = (
                    "No ISIN on the fund/ETF disclosure; shown on its own row and not merged by name."
                )
            slot = grouped_rows.get(key)
            if slot is None:
                grouped_rows[key] = {
                    "weight": row.weight,
                    "row": row,
                    "no_isin": no_isin,
                    "note": note,
                }
            else:
                slot["weight"] = Decimal(slot["weight"]) + row.weight

        equity_weight_sum = sum(
            (Decimal(slot["weight"]) for slot in grouped_rows.values()), ZERO
        )
        if equity_weight_sum > HUNDRED:
            if equity_weight_sum > HUNDRED + WEIGHT_ROUNDING_TOLERANCE:
                # Unreachable because weight_sum above already validated, but keep the rule here.
                scale = Decimal("1")
            else:
                scale = HUNDRED / equity_weight_sum
            remainder_weight = ZERO
        else:
            scale = Decimal("1")
            remainder_weight = HUNDRED - equity_weight_sum

        sorted_keys = sorted(grouped_rows.keys(), key=repr)
        weights: list[Decimal] = []
        for key in sorted_keys:
            weights.append(Decimal(grouped_rows[key]["weight"]) * scale)
        include_not_in_shares = remainder_weight > ZERO or not sorted_keys
        if include_not_in_shares:
            weights.append(remainder_weight if sorted_keys else HUNDRED)
        allocated = _allocate_cents(value, weights)

        stock_keys = list(sorted_keys)
        for key, contrib in zip(stock_keys, allocated[: len(stock_keys)], strict=True):
            slot = grouped_rows[key]
            row = slot["row"]
            assert isinstance(row, MfHoldingRow)
            isin_clean = (row.holding_isin or "").strip().upper() or None
            name = row.holding_name or isin_clean or "Unnamed holding"
            acc = _exposure(
                key,
                isin=isin_clean,
                name=name,
                sector=row.sector,
                market_cap=row.market_cap,
                no_isin=bool(slot["no_isin"]),
                note=slot["note"] if isinstance(slot["note"], str) else None,
                via=h.name,
            )
            acc.fund_value += contrib

        not_in_shares_value = allocated[-1] if include_not_in_shares and allocated else ZERO
        not_in_shares_total += not_in_shares_value
        covered_value += value
        equity_weight_display = _pct(min(equity_weight_sum, HUNDRED))
        not_weight_display = _pct(max(ZERO, HUNDRED - equity_weight_sum))
        funds.append(
            _make_fund(
                h,
                asset_class=asset_class,
                source=source,
                value=value,
                status="covered",
                disclosure_month=month,
                disclosure_source=disclosure_source,
                equity_weight_pct=equity_weight_display,
                not_in_shares_weight_pct=not_weight_display,
                not_in_shares_value=not_in_shares_value,
                stocks_count=len(stock_keys),
            )
        )

    total_value = priced_total if has_priced else None
    return _BaseAnalysis(
        total_value=total_value,
        covered_value=covered_value,
        uncovered_value=uncovered_value,
        not_in_shares_value=not_in_shares_total,
        base_holding_count=base_count,
        funds=funds,
        uncovered=uncovered,
        exposures=exposures,
    )


def _merge_uncovered(rows: list[UncoveredHolding]) -> list[UncoveredHolding]:
    grouped: dict[tuple[int, str], UncoveredHolding] = {}
    for row in rows:
        key = (row.instrument_id, row.reason_code)
        prev = grouped.get(key)
        if prev is None:
            grouped[key] = row
        elif prev.value is None or row.value is None:
            grouped[key] = UncoveredHolding(
                instrument_id=prev.instrument_id,
                name=prev.name,
                isin=prev.isin,
                kind=prev.kind,
                asset_class=prev.asset_class,
                value=None,
                reason_code=prev.reason_code,
                reason_label=prev.reason_label,
                reason_detail=prev.reason_detail,
                disclosure_month=prev.disclosure_month,
            )
        else:
            grouped[key] = UncoveredHolding(
                instrument_id=prev.instrument_id,
                name=prev.name,
                isin=prev.isin,
                kind=prev.kind,
                asset_class=prev.asset_class,
                value=prev.value + row.value,
                reason_code=prev.reason_code,
                reason_label=prev.reason_label,
                reason_detail=prev.reason_detail or row.reason_detail,
                disclosure_month=prev.disclosure_month or row.disclosure_month,
            )
    return sorted(
        grouped.values(),
        key=lambda u: (u.reason_code, -(u.value or ZERO), u.name, u.instrument_id),
    )


def _merge_funds(rows: list[FundLookThrough]) -> list[FundLookThrough]:
    grouped: dict[int, FundLookThrough] = {}
    for row in rows:
        prev = grouped.get(row.instrument_id)
        if prev is None:
            grouped[row.instrument_id] = row
            continue
        value = (
            None
            if prev.market_value is None or row.market_value is None
            else prev.market_value + row.market_value
        )
        ni = (
            None
            if prev.not_in_shares_value is None or row.not_in_shares_value is None
            else prev.not_in_shares_value + row.not_in_shares_value
            if prev.status == "covered" and row.status == "covered"
            else prev.not_in_shares_value
        )
        grouped[row.instrument_id] = FundLookThrough(
            instrument_id=prev.instrument_id,
            name=prev.name,
            isin=prev.isin,
            kind=prev.kind,
            asset_class=prev.asset_class,
            asset_class_source=prev.asset_class_source,
            market_value=value,
            status=prev.status,
            reason_code=prev.reason_code,
            reason_label=prev.reason_label,
            reason_detail=prev.reason_detail or row.reason_detail,
            disclosure_month=prev.disclosure_month or row.disclosure_month,
            disclosure_source=prev.disclosure_source or row.disclosure_source,
            equity_weight_pct=prev.equity_weight_pct
            if prev.equity_weight_pct is not None
            else row.equity_weight_pct,
            not_in_shares_weight_pct=prev.not_in_shares_weight_pct
            if prev.not_in_shares_weight_pct is not None
            else row.not_in_shares_weight_pct,
            not_in_shares_value=ni,
            stocks_count=max(prev.stocks_count, row.stocks_count),
        )
    return sorted(grouped.values(), key=lambda f: (-(f.market_value or ZERO), f.name, f.instrument_id))


def _merge_analyses(analyses: list[_BaseAnalysis]) -> _BaseAnalysis:
    total_values = [a.total_value for a in analyses if a.total_value is not None]
    total_value = sum(total_values, ZERO) if total_values else None
    covered_value = sum((a.covered_value for a in analyses), ZERO)
    uncovered_value = sum((a.uncovered_value for a in analyses), ZERO)
    not_in_shares_value = sum((a.not_in_shares_value for a in analyses), ZERO)
    base_count = sum(a.base_holding_count for a in analyses)
    funds = _merge_funds([f for a in analyses for f in a.funds])
    uncovered = _merge_uncovered([u for a in analyses for u in a.uncovered])
    exposures: dict[tuple[object, ...], _ExposureAcc] = {}
    for analysis in analyses:
        for key, acc in analysis.exposures.items():
            prev = exposures.get(key)
            if prev is None:
                exposures[key] = _ExposureAcc(
                    key=acc.key,
                    isin=acc.isin,
                    name=acc.name,
                    sector=acc.sector,
                    market_cap=acc.market_cap,
                    direct_value=acc.direct_value,
                    fund_value=acc.fund_value,
                    via_names=set(acc.via_names),
                    no_isin=acc.no_isin,
                    note=acc.note,
                )
            else:
                prev.direct_value += acc.direct_value
                prev.fund_value += acc.fund_value
                prev.via_names.update(acc.via_names)
                prev.sector = prev.sector or acc.sector
                prev.market_cap = prev.market_cap or acc.market_cap
                prev.note = prev.note or acc.note
    return _BaseAnalysis(
        total_value=total_value,
        covered_value=covered_value,
        uncovered_value=uncovered_value,
        not_in_shares_value=not_in_shares_value,
        base_holding_count=base_count,
        funds=funds,
        uncovered=uncovered,
        exposures=exposures,
    )


def _coverage_quality(base: _BaseAnalysis) -> Quality:
    reasons: list[QualityReason] = []
    for u in base.uncovered:
        reasons.append(
            make_reason(
                u.reason_code,
                count=1,
                value=u.value,
                detail=u.reason_detail,
            )
        )
    if base.base_holding_count == 0:
        return figure_quality(
            "look_through",
            reasons,
            empty=True,
            empty_note="No shares, ETFs or funds in this scope — nothing to look through.",
        )
    return figure_quality(
        "look_through",
        reasons,
        figure_known=base.total_value is not None,
    )


def compute_look_through(
    ledger: Ledger,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    holdings_list: list[HoldingSummary] | None = None,
    staleness_days: Mapping[str, int] | None = None,
    replay: ReplayResult | None = None,
) -> LookThroughReport:
    """Compute look-through coverage, exposures, SEBI overlap, allocations, and plan audit."""
    with localcontext() as ctx:
        # Accepted 15-digit event edits can make values exceed the default 28-digit context.
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        return _compute_look_through(
            ledger,
            pan=pan,
            bucket=bucket,
            holdings_list=holdings_list,
            staleness_days=staleness_days,
            replay=replay,
        )


def _compute_look_through(
    ledger: Ledger,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    holdings_list: list[HoldingSummary] | None = None,
    staleness_days: Mapping[str, int] | None = None,
    replay: ReplayResult | None = None,
) -> LookThroughReport:
    rep = replay
    if holdings_list is None:
        if rep is None:
            rep = replay_lots(ledger)
        holdings_list = compute_holdings(ledger, rep, pan=pan, bucket=bucket)

    if pan is None and ledger.pans:
        if rep is None:
            rep = replay_lots(ledger)
        analyses = [
            _analyze_base(
                ledger,
                compute_holdings(ledger, rep, pan=p, bucket=bucket),
                staleness_days=staleness_days,
            )
            for p in sorted(ledger.pans)
        ]
        base = _merge_analyses(analyses)
    else:
        base = _analyze_base(ledger, holdings_list, staleness_days=staleness_days)

    coverage_quality = _coverage_quality(base)
    total_value = base.total_value
    covered_value = base.covered_value
    uncovered_value = base.uncovered_value
    coverage_pct = (
        _pct(covered_value / total_value * HUNDRED)
        if total_value is not None and total_value > ZERO
        else (Decimal("0.0") if total_value == ZERO else None)
    )

    # 1. Asset allocation across the whole portfolio (unchanged overview mix; all priced holdings).
    total_portfolio = sum(
        (
            h.market_value
            for h in holdings_list
            if h.market_value is not None and h.market_value > ZERO
        ),
        ZERO,
    )
    bucket_totals: dict[str, Decimal] = defaultdict(Decimal)
    for h in holdings_list:
        val = h.market_value or ZERO
        if val <= ZERO:
            continue
        lbl = classify_asset_label(
            h.kind,
            h.scheme_basis,
            name=h.name,
            category=h.category,
            sub_category=h.sub_category,
            ticker=h.ticker,
            guessed=h.scheme_basis_source == "guess",
        )
        bucket_totals[lbl] += val
    asset_allocation = [
        BreakdownSlice(
            label=k,
            value=_money(v),
            pct=_pct(v / total_portfolio * HUNDRED) if total_portfolio > ZERO else Decimal("0.0"),
        )
        for k, v in sorted(bucket_totals.items(), key=lambda x: x[1], reverse=True)
    ]

    # 2. Build company exposures from the merged base. A company's percentage is its share of
    # look-through company exposure (all real companies, direct plus through funds/ETFs); each
    # covered fund's not-in-shares cash/debt part is not a company and is excluded.
    exposure_values = [
        (acc, acc.direct_value + acc.fund_value)
        for acc in base.exposures.values()
        if acc.direct_value + acc.fund_value > ZERO
    ]
    company_total = sum((val for _, val in exposure_values), ZERO)
    underlying: list[UnderlyingExposure] = []
    for acc, total_val in exposure_values:
        underlying.append(
            UnderlyingExposure(
                isin=acc.isin,
                name=acc.name,
                sector=acc.sector or "Unclassified",
                market_cap=acc.market_cap or "Unclassified",
                direct_value=acc.direct_value,
                fund_value=acc.fund_value,
                total_value=total_val,
                direct_pct=_pct(acc.direct_value / company_total * HUNDRED)
                if company_total > ZERO
                else Decimal("0.0"),
                fund_pct=_pct(acc.fund_value / company_total * HUNDRED)
                if company_total > ZERO
                else Decimal("0.0"),
                total_pct=_pct(total_val / company_total * HUNDRED)
                if company_total > ZERO
                else Decimal("0.0"),
                via_names=tuple(sorted(acc.via_names)),
                no_isin=acc.no_isin,
                note=acc.note,
            )
        )
    underlying.sort(key=lambda u: (-u.total_value, u.isin or "", u.name))
    weights = [u.total_value / company_total for u in underlying] if company_total > ZERO else []
    eff_stocks = effective_stocks(weights)
    top_10 = (
        min(HUNDRED, sum((u.total_pct for u in underlying[:10]), ZERO)).quantize(TENTH)
        if underlying
        else None
    )

    sector_totals: dict[str, Decimal] = defaultdict(Decimal)
    cap_totals: dict[str, Decimal] = defaultdict(Decimal)
    for u in underlying:
        sector_totals[u.sector] += u.total_value
        cap_totals[u.market_cap] += u.total_value
    sector_allocation = [
        BreakdownSlice(
            label=k,
            value=_money(v),
            pct=_pct(v / company_total * HUNDRED) if company_total > ZERO else Decimal("0.0"),
        )
        for k, v in sorted(sector_totals.items(), key=lambda x: x[1], reverse=True)
    ]
    cap_allocation = [
        BreakdownSlice(
            label=k,
            value=_money(v),
            pct=_pct(v / company_total * HUNDRED) if company_total > ZERO else Decimal("0.0"),
        )
        for k, v in sorted(cap_totals.items(), key=lambda x: x[1], reverse=True)
    ]

    # 3. Plan audit (all mutual funds, including debt/regular plans).
    plan_audit: list[PlanAuditRow] = []
    regular_val = ZERO
    total_drag = ZERO
    for h in holdings_list:
        if h.kind != "mutual_fund":
            continue
        val = h.market_value or ZERO
        if val <= ZERO:
            continue
        plan_t = (h.plan_type or ("regular" if "regular" in h.name.lower() else "direct")).lower()
        drag: Decimal | None = None
        if plan_t == "regular":
            regular_val += val
            spread = Decimal("0.0075")
            if h.ter is not None and h.ter > ZERO:
                spread = min(spread, h.ter / HUNDRED)
            drag = _money(val * spread)
            total_drag += drag
        plan_audit.append(
            PlanAuditRow(
                instrument_id=h.instrument_id,
                scheme_name=h.name,
                isin=h.isin,
                plan_type=plan_t,
                market_value=_money(val),
                ter=h.ter,
                estimated_annual_drag=drag,
            )
        )

    # 4. Pairwise MF overlap matrix (covered equity mutual funds with unhedged equity rows).
    covered_mf = [
        f
        for f in base.funds
        if f.kind == "mutual_fund"
        and f.status == "covered"
        and f.disclosure_month is not None
        and any(
            not r.is_hedged and r.asset_type == "equity" and r.weight > ZERO
            for r in _latest_month_rows(ledger.mf_holdings.get(f.instrument_id, []))
        )
    ]
    mf_latest_rows = {
        f.instrument_id: _latest_month_rows(ledger.mf_holdings.get(f.instrument_id, []))
        for f in covered_mf
    }
    overlap_matrix: list[OverlapCell] = []
    for i in range(len(covered_mf)):
        a = covered_mf[i]
        for j in range(len(covered_mf)):
            b = covered_mf[j]
            pct, cnt = overlap(mf_latest_rows[a.instrument_id], mf_latest_rows[b.instrument_id])
            overlap_matrix.append(
                OverlapCell(
                    scheme_a_id=a.instrument_id,
                    scheme_a_name=a.name,
                    scheme_b_id=b.instrument_id,
                    scheme_b_name=b.name,
                    overlap_pct=pct,
                    common_stocks=cnt,
                )
            )

    return LookThroughReport(
        total_value=total_value,
        covered_value=covered_value,
        uncovered_value=uncovered_value,
        coverage_pct=coverage_pct,
        not_in_shares_value=base.not_in_shares_value,
        base_description=BASE_DESCRIPTION,
        coverage_description=COVERAGE_DESCRIPTION,
        stock_pct_base=STOCK_PCT_BASE,
        coverage_quality=coverage_quality,
        effective_stocks=eff_stocks,
        top_10_concentration_pct=top_10,
        underlying_stocks=underlying,
        funds=base.funds,
        uncovered_holdings=base.uncovered,
        overlap_matrix=overlap_matrix,
        asset_allocation=asset_allocation,
        sector_allocation=sector_allocation,
        market_cap_allocation=cap_allocation,
        plan_audit=sorted(
            plan_audit,
            key=lambda p: (0 if p.plan_type == "regular" else 1, -p.market_value),
        ),
        regular_plan_value=regular_val,
        estimated_annual_commission_drag=total_drag,
    )


def _money_text(value: Decimal | None) -> str | None:
    return f"{value:.2f}" if value is not None else None


def _pct_text(value: Decimal | None) -> str | None:
    return f"{value:.1f}" if value is not None else None


def lookthrough_payload(
    lt: LookThroughReport, *, pan_id: str | None = None
) -> dict[str, object]:
    """One JSON-ready shape shared by the Web API and MCP so their numbers match exactly."""
    return {
        "base_description": lt.base_description,
        "coverage_description": lt.coverage_description,
        "stock_pct_base": lt.stock_pct_base,
        "total_value": _money_text(lt.total_value),
        "covered_value": f"{lt.covered_value:.2f}",
        "uncovered_value": f"{lt.uncovered_value:.2f}",
        "coverage_pct": _pct_text(lt.coverage_pct),
        "not_in_shares_value": f"{lt.not_in_shares_value:.2f}",
        "coverage_quality": quality_payload(lt.coverage_quality, pan_id=pan_id),
        "effective_stocks": str(lt.effective_stocks) if lt.effective_stocks is not None else None,
        "top_10_concentration_pct": _pct_text(lt.top_10_concentration_pct),
        "underlying_stocks": [
            {
                "isin": u.isin,
                "name": u.name,
                "sector": u.sector,
                "market_cap": u.market_cap,
                "direct_value": f"{u.direct_value:.2f}",
                "fund_value": f"{u.fund_value:.2f}",
                "total_value": f"{u.total_value:.2f}",
                "direct_pct": _pct_text(u.direct_pct),
                "fund_pct": _pct_text(u.fund_pct),
                "total_pct": _pct_text(u.total_pct),
                "via_names": list(u.via_names),
                "no_isin": u.no_isin,
                "note": u.note,
            }
            for u in lt.underlying_stocks
        ],
        "funds": [
            {
                "instrument_id": f.instrument_id,
                "name": f.name,
                "isin": f.isin,
                "kind": f.kind,
                "asset_class": f.asset_class,
                "asset_class_source": f.asset_class_source,
                "market_value": _money_text(f.market_value),
                "status": f.status,
                "reason_code": f.reason_code,
                "reason_label": f.reason_label,
                "reason_detail": f.reason_detail,
                "disclosure_month": f.disclosure_month,
                "disclosure_source": f.disclosure_source,
                "equity_weight_pct": _pct_text(f.equity_weight_pct),
                "not_in_shares_weight_pct": _pct_text(f.not_in_shares_weight_pct),
                "not_in_shares_value": _money_text(f.not_in_shares_value),
                "stocks_count": f.stocks_count,
            }
            for f in lt.funds
        ],
        "uncovered_holdings": [
            {
                "instrument_id": u.instrument_id,
                "name": u.name,
                "isin": u.isin,
                "kind": u.kind,
                "asset_class": u.asset_class,
                "value": _money_text(u.value),
                "reason_code": u.reason_code,
                "reason_label": u.reason_label,
                "reason_detail": u.reason_detail,
                "disclosure_month": u.disclosure_month,
            }
            for u in lt.uncovered_holdings
        ],
        "overlap_matrix": [
            {
                "scheme_a_id": c.scheme_a_id,
                "scheme_a_name": c.scheme_a_name,
                "scheme_b_id": c.scheme_b_id,
                "scheme_b_name": c.scheme_b_name,
                "overlap_pct": _pct_text(c.overlap_pct),
                "common_stocks": c.common_stocks,
            }
            for c in lt.overlap_matrix
        ],
        "asset_allocation": [
            {"label": s.label, "value": f"{s.value:.2f}", "pct": _pct_text(s.pct)}
            for s in lt.asset_allocation
        ],
        "sector_allocation": [
            {"label": s.label, "value": f"{s.value:.2f}", "pct": _pct_text(s.pct)}
            for s in lt.sector_allocation
        ],
        "market_cap_allocation": [
            {"label": s.label, "value": f"{s.value:.2f}", "pct": _pct_text(s.pct)}
            for s in lt.market_cap_allocation
        ],
        "plan_audit": [
            {
                "instrument_id": p.instrument_id,
                "scheme_name": p.scheme_name,
                "isin": p.isin,
                "plan_type": p.plan_type,
                "market_value": f"{p.market_value:.2f}",
                "ter": str(p.ter) if p.ter is not None else None,
                "estimated_annual_drag": _money_text(p.estimated_annual_drag),
            }
            for p in lt.plan_audit
        ],
        "regular_plan_value": f"{lt.regular_plan_value:.2f}",
        "estimated_annual_commission_drag": f"{lt.estimated_annual_commission_drag:.2f}",
    }
