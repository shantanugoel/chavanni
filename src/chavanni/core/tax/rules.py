"""Dated Indian capital gains tax rule tables (FY 2017-18 through FY 2026-27)."""

from __future__ import annotations

import calendar
import re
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

# The dated rule table verified in docs/tax-rules.md covers FY 2017-18 (AY 2018-19) to
# FY 2026-27 (the first tax year of the 2025 Act). Any other year is shown "not verified".
RULE_TABLE_FIRST_FY_START = 2017
RULE_TABLE_LAST_FY_START = 2026

# Rates and thresholds quoted in docs/tax-rules.md (Verified, checked 2026-12-17).
# See docs/tax-rules.md#section-111a-stcg and docs/tax-rules.md#section-112a-exemption
STCG_111A_RATE_BEFORE_BUDGET_2024 = Decimal("15")
STCG_111A_RATE_FROM_BUDGET_2024 = Decimal("20")
LTCG_112A_RATE_BEFORE_BUDGET_2024 = Decimal("10")
LTCG_112A_RATE_FROM_BUDGET_2024 = Decimal("12.5")
LTCG_112_RATE_BEFORE_BUDGET_2024 = Decimal("20")
LTCG_112_RATE_FROM_BUDGET_2024 = Decimal("12.5")
EQUITY_LTCG_EXEMPTION_OLD = Decimal("100000")
EQUITY_LTCG_EXEMPTION_NEW = Decimal("125000")

_FY_RE = re.compile(r"^(\d{4})-(\d{2})$")


def _fy_start_year(fy: str) -> int:
    clean = fy.strip()
    match = _FY_RE.match(clean)
    if not match:
        raise ValueError(f"Invalid Indian FY '{fy}'; expected YYYY-YY (e.g. 2026-27).")
    start = int(match.group(1))
    if int(match.group(2)) != (start + 1) % 100:
        raise ValueError(f"Invalid Indian FY '{fy}'; end year does not follow start year.")
    return start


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
    start_year = _fy_start_year(fy)
    if start_year >= 2024:
        return EQUITY_LTCG_EXEMPTION_NEW
    return EQUITY_LTCG_EXEMPTION_OLD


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
                rate_pct=LTCG_112A_RATE_FROM_BUDGET_2024 if post_budget_24 else LTCG_112A_RATE_BEFORE_BUDGET_2024,
                holding_days=days,
                ltcg_threshold_days=threshold,
            )
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="111A",
            term="STCG",
            rate_pct=STCG_111A_RATE_FROM_BUDGET_2024 if post_budget_24 else STCG_111A_RATE_BEFORE_BUDGET_2024,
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
                rate_pct=LTCG_112_RATE_FROM_BUDGET_2024 if post_budget_24 else LTCG_112_RATE_BEFORE_BUDGET_2024,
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
            rate_pct=LTCG_112_RATE_FROM_BUDGET_2024 if post_budget_24 else LTCG_112_RATE_BEFORE_BUDGET_2024,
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


@dataclass(frozen=True, slots=True)
class TaxRateLabels:
    """Display labels for the tax rates and exemptions in a selected financial year.

    Rates come from the same dated constants used by ``classify_disposal()`` and
    ``equity_ltcg_exemption()``. A year the verified rule table does not cover is shown
    explicitly as "not verified" rather than guessing a rate.
    """

    fy: str
    rule_version: str
    status: str  # verified | not_verified
    rule_ref: str
    stcg_111a_label: str
    stcg_111a_rate_label: str
    stcg_111a_note: str
    ltcg_112a_label: str
    ltcg_112a_rate_label: str
    ltcg_112a_exemption_label: str
    ltcg_112a_note: str
    ltcg_112_label: str
    ltcg_112_rate_label: str
    ltcg_112_note: str
    debt_50aa_label: str
    debt_50aa_note: str


def _pct(rate: Decimal) -> str:
    text = f"{rate:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{text}%"


def _inr(amount: Decimal) -> str:
    digits = f"{int(amount):d}"
    if len(digits) <= 3:
        grouped = digits
    else:
        last_three = digits[-3:]
        rest = digits[:-3]
        parts: list[str] = []
        while len(rest) > 2:
            parts.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            parts.insert(0, rest)
        grouped = ",".join([*parts, last_three])
    return f"₹{grouped}"


def fy_tax_labels(fy: str) -> TaxRateLabels:
    """Return the dated rate labels for an Indian financial year like ``2026-27``."""
    clean = fy.strip()
    start = _fy_start_year(clean)
    if start < RULE_TABLE_FIRST_FY_START or start > RULE_TABLE_LAST_FY_START:
        unknown = "not verified"
        note = (
            f"The verified rule table does not cover FY {clean}; the rate is not verified. "
            "See docs/tax-rules.md#which-act-applies."
        )
        return TaxRateLabels(
            fy=clean,
            rule_version=RULE_VERSION,
            status="not_verified",
            rule_ref="docs/tax-rules.md",
            stcg_111a_label=f"Equity STCG (111A @ {unknown})",
            stcg_111a_rate_label=unknown,
            stcg_111a_note=note,
            ltcg_112a_label=f"Equity LTCG (112A @ {unknown})",
            ltcg_112a_rate_label=unknown,
            ltcg_112a_exemption_label=unknown,
            ltcg_112a_note=note,
            ltcg_112_label=f"Other LTCG (112 @ {unknown})",
            ltcg_112_rate_label=unknown,
            ltcg_112_note=note,
            debt_50aa_label="Debt / other (Slab — not verified)",
            debt_50aa_note=note,
        )

    if start == 2017:
        # FY 2017-18 (transfers up to 31 March 2018) was exempt under s.10(38).
        # See docs/tax-rules.md#section-112a-exemption
        stcg_rate = _pct(STCG_111A_RATE_BEFORE_BUDGET_2024)
        l112_rate = _pct(LTCG_112_RATE_BEFORE_BUDGET_2024)
        return TaxRateLabels(
            fy=clean,
            rule_version=RULE_VERSION,
            status="verified",
            rule_ref="docs/tax-rules.md",
            stcg_111a_label=f"Equity STCG (111A @ {stcg_rate})",
            stcg_111a_rate_label=stcg_rate,
            stcg_111a_note=(
                "Short-term capital gains on listed equity and equity-oriented funds are taxed "
                f"at {stcg_rate} for transfers before 23 July 2024. See "
                "docs/tax-rules.md#section-111a-stcg."
            ),
            ltcg_112a_label="Equity LTCG (exempt under s.10(38); still estimated at 10% here)",
            ltcg_112a_rate_label="Exempt under s.10(38)",
            ltcg_112a_exemption_label="Not applicable (exempt under s.10(38))",
            ltcg_112a_note=(
                "Long-term gains on listed equity and equity-oriented funds were exempt under "
                "s.10(38) up to 31 March 2018. The estimate does not apply this yet: it still taxes "
                "them at 10%, so it is too high. See docs/tax-rules.md#section-112a-exemption."
            ),
            ltcg_112_label=f"Other LTCG (112 @ {l112_rate})",
            ltcg_112_rate_label=f"{l112_rate} with indexation",
            ltcg_112_note=(
                f"Long-term gains outside s.112A were taxed at {l112_rate} after indexation for "
                "transfers before 23 July 2024; listed securities other than units are capped at "
                "10% of the gain. The estimate here uses the gain without indexation. "
                "See docs/tax-rules.md#section-112-ltcg."
            ),
            debt_50aa_label="Debt / other (Slab)",
            debt_50aa_note=(
                "Section 50AA does not apply before FY 2023-24; short-term gains on debt assets "
                "are taxed at your slab rate. See docs/tax-rules.md#holding-periods."
            ),
        )

    if start < 2024:
        stcg_rate = _pct(STCG_111A_RATE_BEFORE_BUDGET_2024)
        ltcg_rate = _pct(LTCG_112A_RATE_BEFORE_BUDGET_2024)
        l112_rate = _pct(LTCG_112_RATE_BEFORE_BUDGET_2024)
        exemption = _inr(EQUITY_LTCG_EXEMPTION_OLD)
        return TaxRateLabels(
            fy=clean,
            rule_version=RULE_VERSION,
            status="verified",
            rule_ref="docs/tax-rules.md",
            stcg_111a_label=f"Equity STCG (111A @ {stcg_rate})",
            stcg_111a_rate_label=stcg_rate,
            stcg_111a_note=(
                "Short-term capital gains on listed equity and equity-oriented funds are taxed "
                f"at {stcg_rate} for transfers before 23 July 2024. See "
                "docs/tax-rules.md#section-111a-stcg."
            ),
            ltcg_112a_label=f"Equity LTCG (112A @ {ltcg_rate})",
            ltcg_112a_rate_label=ltcg_rate,
            ltcg_112a_exemption_label=exemption,
            ltcg_112a_note=(
                "Long-term capital gains on listed equity and equity-oriented funds are taxed "
                f"at {ltcg_rate} above {exemption} per PAN per year for transfers before "
                "23 July 2024. See docs/tax-rules.md#section-112a-exemption."
            ),
            ltcg_112_label=f"Other LTCG (112 @ {l112_rate})",
            ltcg_112_rate_label=f"{l112_rate} with indexation",
            ltcg_112_note=(
                f"Long-term gains outside s.112A were taxed at {l112_rate} after indexation for "
                "transfers before 23 July 2024; listed securities other than units are capped at "
                "10% of the gain. The estimate here uses the gain without indexation. "
                "See docs/tax-rules.md#section-112-ltcg."
            ),
            debt_50aa_label=(
                "Debt / 50AA (Slab)" if start >= 2023 else "Debt / other (Slab)"
            ),
            debt_50aa_note=(
                "Gains on specified mutual funds acquired on or after 1 April 2023 are "
                "short-term and taxed at your slab rate; short-term gains on other debt assets "
                "are also at slab rate. See docs/tax-rules.md#section-50aa-specified-mutual-fund."
                if start >= 2023
                else "Section 50AA does not apply before FY 2023-24; short-term gains on debt "
                "assets are taxed at your slab rate. See docs/tax-rules.md#holding-periods."
            ),
        )

    if start == 2024:
        stcg_rate = (
            f"{_pct(STCG_111A_RATE_BEFORE_BUDGET_2024)} before 23 Jul 2024; "
            f"{_pct(STCG_111A_RATE_FROM_BUDGET_2024)} on or after 23 Jul 2024"
        )
        ltcg_rate = (
            f"{_pct(LTCG_112A_RATE_BEFORE_BUDGET_2024)} before 23 Jul 2024; "
            f"{_pct(LTCG_112A_RATE_FROM_BUDGET_2024)} on or after 23 Jul 2024"
        )
        l112_rate = (
            f"{_pct(LTCG_112_RATE_BEFORE_BUDGET_2024)} before 23 Jul 2024; "
            f"{_pct(LTCG_112_RATE_FROM_BUDGET_2024)} on or after 23 Jul 2024"
        )
        exemption = _inr(EQUITY_LTCG_EXEMPTION_NEW)
        return TaxRateLabels(
            fy=clean,
            rule_version=RULE_VERSION,
            status="verified",
            rule_ref="docs/tax-rules.md",
            stcg_111a_label=f"Equity STCG (111A @ {stcg_rate})",
            stcg_111a_rate_label=stcg_rate,
            stcg_111a_note=(
                f"FA24 split s.111A into {_pct(STCG_111A_RATE_BEFORE_BUDGET_2024)} for transfers "
                f"before 23 July 2024 and {_pct(STCG_111A_RATE_FROM_BUDGET_2024)} for transfers "
                "on or after that date. See docs/tax-rules.md#section-111a-stcg."
            ),
            ltcg_112a_label=f"Equity LTCG (112A @ {ltcg_rate})",
            ltcg_112a_rate_label=ltcg_rate,
            ltcg_112a_exemption_label=exemption,
            ltcg_112a_note=(
                "FA24 split the s.112A rate at 23 July 2024 (10% before, 12.5% on or after). "
                f"The {exemption} exemption applies once to the whole of FY {clean} across "
                "gains before and after that date. See "
                "docs/tax-rules.md#section-112a-exemption."
            ),
            ltcg_112_label=f"Other LTCG (112 @ {l112_rate})",
            ltcg_112_rate_label=l112_rate,
            ltcg_112_note=(
                "FA24 split s.112 at 23 July 2024: 20% with indexation before, 12.5% without "
                "indexation on or after. The estimate here uses the gain without indexation in "
                "both cases. See docs/tax-rules.md#section-112-ltcg."
            ),
            debt_50aa_label="Debt / 50AA (Slab)",
            debt_50aa_note=(
                "Gains on specified mutual funds acquired on or after 1 April 2023 are "
                "short-term and taxed at your slab rate; short-term gains on other debt assets "
                "are also at slab rate. See docs/tax-rules.md#section-50aa-specified-mutual-fund."
            ),
        )

    # FY 2025-26 and FY 2026-27 (the 2025 Act from tax year 2026-27).
    stcg_rate = _pct(STCG_111A_RATE_FROM_BUDGET_2024)
    ltcg_rate = _pct(LTCG_112A_RATE_FROM_BUDGET_2024)
    l112_rate = _pct(LTCG_112_RATE_FROM_BUDGET_2024)
    exemption = _inr(EQUITY_LTCG_EXEMPTION_NEW)
    return TaxRateLabels(
        fy=clean,
        rule_version=RULE_VERSION,
        status="verified",
        rule_ref="docs/tax-rules.md",
        stcg_111a_label=f"Equity STCG (111A @ {stcg_rate})",
        stcg_111a_rate_label=stcg_rate,
        stcg_111a_note=(
            "Short-term capital gains on listed equity and equity-oriented funds are taxed "
            f"at {stcg_rate} for transfers on or after 23 July 2024, and under the 2025 Act "
            "from tax year 2026-27. See docs/tax-rules.md#section-111a-stcg."
        ),
        ltcg_112a_label=f"Equity LTCG (112A @ {ltcg_rate})",
        ltcg_112a_rate_label=ltcg_rate,
        ltcg_112a_exemption_label=exemption,
        ltcg_112a_note=(
            "Long-term capital gains on listed equity and equity-oriented funds are taxed "
            f"at {ltcg_rate} above {exemption} per PAN per year, with the same rate under the "
            "2025 Act from tax year 2026-27. See docs/tax-rules.md#section-112a-exemption."
        ),
        ltcg_112_label=f"Other LTCG (112 @ {l112_rate})",
        ltcg_112_rate_label=l112_rate,
        ltcg_112_note=(
            f"Long-term gains outside s.112A are taxed at {l112_rate} without indexation for "
            "transfers on or after 23 July 2024, and under the 2025 Act from tax year 2026-27. "
            "See docs/tax-rules.md#section-112-ltcg."
        ),
        debt_50aa_label="Debt / 50AA (Slab)",
        debt_50aa_note=(
            "Gains on specified mutual funds acquired on or after 1 April 2023 are short-term "
            "and taxed at your slab rate; short-term gains on other debt assets are also at "
            "slab rate. See docs/tax-rules.md#section-50aa-specified-mutual-fund."
        ),
    )
