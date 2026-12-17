"""Dated Indian capital gains tax rule tables (FY 2024-25 through FY 2026-27+)."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

# See docs/tax-rules.md#section-112a-exemption and docs/tax-rules.md#holding-periods
BUDGET_2024_CUTOFF = date(2024, 7, 23)
# See docs/tax-rules.md#section-50aa-specified-mutual-fund
SECTION_50AA_CUTOFF = date(2023, 4, 1)
# See docs/tax-rules.md#grandfathering-31-jan-2018
GRANDFATHERING_DATE = date(2018, 1, 31)

RULE_VERSION = "IN-FY2026-27-v1"


def add_months(d: date, months: int) -> date:
    """Add calendar months clamping day to target month's end (for Sec 2(42A) holding period)."""
    # See docs/tax-rules.md#holding-periods
    total_months = (d.year * 12 + (d.month - 1)) + months
    year, month_idx = divmod(total_months, 12)
    month = month_idx + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


@dataclass(frozen=True, slots=True)
class TaxRuleDecision:
    rule_version: str
    section: str  # 112A | 111A | 112 | 50AA | EXEMPT | SLAB
    term: str  # LTCG | STCG | EXEMPT
    rate_pct: Decimal | None  # None means slab rate
    holding_days: int
    ltcg_threshold_days: int


def equity_ltcg_exemption(fy: str) -> Decimal:
    """Annual per-PAN Section 112A exemption limit."""
    # See docs/tax-rules.md#section-112a-exemption
    start_year = int(fy.split("-")[0])
    if start_year >= 2024:
        return Decimal("125000")
    return Decimal("100000")


def classify_disposal(
    *,
    kind: str,
    scheme_basis: str,
    acq_date: date,
    sell_date: date,
    sell_event_type: str,
    is_sgb_primary: bool,
) -> TaxRuleDecision:
    """Classify a closed lot match under Indian Income-tax rules."""
    days = (sell_date - acq_date).days

    # Sovereign Gold Bonds: RBI maturity redemption of primary subscription is exempt
    # See docs/tax-rules.md#sgb-redemption-exemption
    if kind == "sgb" and is_sgb_primary and sell_event_type == "REDEMPTION":
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="EXEMPT",
            term="EXEMPT",
            rate_pct=Decimal("0"),
            holding_days=days,
            ltcg_threshold_days=2922,
        )

    post_budget_24 = sell_date >= BUDGET_2024_CUTOFF

    # Listed Indian Equity, Equity ETF, Equity-oriented Mutual Fund (>12 calendar months)
    # See docs/tax-rules.md#section-111a-stcg, docs/tax-rules.md#section-112a-exemption
    if scheme_basis == "equity_oriented":
        anniv = add_months(acq_date, 12)
        threshold = (anniv - acq_date).days
        if sell_date > anniv:
            return TaxRuleDecision(
                rule_version=RULE_VERSION,
                section="112A",
                term="LTCG",
                rate_pct=Decimal("12.5") if post_budget_24 else Decimal("10"),
                holding_days=days,
                ltcg_threshold_days=threshold,
            )
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="111A",
            term="STCG",
            rate_pct=Decimal("20") if post_budget_24 else Decimal("15"),
            holding_days=days,
            ltcg_threshold_days=threshold,
        )

    # Specified Mutual Fund (Section 50AA — debt/liquid <=35% equity)
    # See docs/tax-rules.md#section-50aa-specified-mutual-fund
    if scheme_basis == "specified_mf":
        if acq_date >= SECTION_50AA_CUTOFF:
            return TaxRuleDecision(
                rule_version=RULE_VERSION,
                section="50AA",
                term="STCG",
                rate_pct=None,  # Slab rate
                holding_days=days,
                ltcg_threshold_days=999999,
            )
        months = 24 if post_budget_24 else 36
        anniv = add_months(acq_date, months)
        threshold = (anniv - acq_date).days
        if sell_date > anniv:
            return TaxRuleDecision(
                rule_version=RULE_VERSION,
                section="112",
                term="LTCG",
                rate_pct=Decimal("12.5") if post_budget_24 else Decimal("20"),
                holding_days=days,
                ltcg_threshold_days=threshold,
            )
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="SLAB",
            term="STCG",
            rate_pct=None,
            holding_days=days,
            ltcg_threshold_days=threshold,
        )

    # Other assets: post-23-Jul-2024 listed ETFs & listed SGB secondary sales are >12m; unlisted >24m
    # See docs/tax-rules.md#holding-periods and docs/tax-rules.md#section-112-ltcg
    is_listed_12m = post_budget_24 and (
        kind == "etf" or (kind == "sgb" and sell_event_type == "SELL")
    )
    months = 12 if is_listed_12m else (24 if post_budget_24 else 36)
    anniv = add_months(acq_date, months)
    threshold = (anniv - acq_date).days
    if sell_date > anniv:
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="112",
            term="LTCG",
            rate_pct=Decimal("12.5") if post_budget_24 else Decimal("20"),
            holding_days=days,
            ltcg_threshold_days=threshold,
        )
    return TaxRuleDecision(
        rule_version=RULE_VERSION,
        section="SLAB",
        term="STCG",
        rate_pct=None,
        holding_days=days,
        ltcg_threshold_days=threshold,
    )


def open_lot_term(
    *,
    kind: str,
    scheme_basis: str,
    acq_date: date,
    on_date: date,
    is_sgb_primary: bool,
) -> TaxRuleDecision:
    """Term an open lot would have if sold on `on_date`.

    Holdings, Lots, MCP and tax harvesting all use this so that a lot shows the same term as the
    Tax page would give the same sale: it is `classify_disposal` for a market sale.
    """
    return classify_disposal(
        kind=kind,
        scheme_basis=scheme_basis,
        acq_date=acq_date,
        sell_date=on_date,
        sell_event_type="SELL",
        is_sgb_primary=is_sgb_primary,
    )
