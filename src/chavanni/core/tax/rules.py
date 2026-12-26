"""Dated Indian capital gains tax rule tables (FY 2017-18 through FY 2026-27)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from chavanni.core.clock import add_months as add_months
from chavanni.core.clock import indian_fy
from chavanni.core.labels import join_notes as _join_notes
from chavanni.core.number_format import format_inr
from chavanni.core.rounding import to_paisa
from chavanni.core.sgb import SgbDetails

# See docs/tax-rules.md#section-112a-exemption and docs/tax-rules.md#holding-periods
BUDGET_2024_CUTOFF = date(2024, 7, 23)
# See docs/tax-rules.md#section-50aa-specified-mutual-fund
SECTION_50AA_CUTOFF = date(2023, 4, 1)
# The new "Specified Mutual Fund" definition (more than 65% in debt and money-market instruments)
# governs every transfer from FY 2025-26 on, whatever the purchase date. Before it, the old one
# (not more than 35% in domestic equity shares) applies.
# See docs/tax-rules.md#section-50aa-specified-mutual-fund
SPECIFIED_FUND_NEW_DEFINITION_FROM = date(2025, 4, 1)
# See docs/tax-rules.md#grandfathering-31-jan-2018
GRANDFATHERING_DATE = date(2018, 1, 31)

RULE_VERSION = "IN-FY2026-27-v2"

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

# Form ITR-2, Schedule OS item 10: the five periods in which dividends (and other income) are
# reported. Dates come from the notified forms for AY 2023-24 and AY 2026-27, not from memory.
# (month, day) values are resolved against the financial year's start year in income.py.
@dataclass(frozen=True, slots=True)
class DividendPeriodSpec:
    key: str
    label: str
    start_month: int
    start_day: int
    start_year_offset: int
    end_month: int
    end_day: int
    end_year_offset: int


DIVIDEND_PERIODS: tuple[DividendPeriodSpec, ...] = (
    DividendPeriodSpec("P1", "Up to 15 June", 4, 1, 0, 6, 15, 0),
    DividendPeriodSpec("P2", "16 June to 15 September", 6, 16, 0, 9, 15, 0),
    DividendPeriodSpec("P3", "16 September to 15 December", 9, 16, 0, 12, 15, 0),
    DividendPeriodSpec("P4", "16 December to 15 March", 12, 16, 0, 3, 15, 1),
    DividendPeriodSpec("P5", "16 March to 31 March", 3, 16, 1, 3, 31, 1),
)

_DIVIDEND_PERIOD_RULE_BY_FY = {
    "2022-23": "dividend_periods_itr2_ay2023_24",
    "2025-26": "dividend_periods_itr2_ay2026_27",
}
DIVIDEND_PERIOD_UNCHECKED_RULE_ID = "dividend_periods_itr2_unchecked"


def dividend_period_rule_ids(fy: str) -> tuple[str, ...]:
    """The dated rule id for this FY: checked AY 2023-24 and AY 2026-27 forms, or not checked."""
    return (_DIVIDEND_PERIOD_RULE_BY_FY.get(fy.strip(), DIVIDEND_PERIOD_UNCHECKED_RULE_ID),)


def dividend_period_basis(fy: str) -> str:
    """Plain-language basis shown in API, MCP, page and pack for the five dividend periods."""
    clean = fy.strip()
    base = (
        "Form ITR-2, Schedule OS item 10 periods: up to 15 June, 16 June to 15 September, "
        "16 September to 15 December, 16 December to 15 March, 16 March to 31 March."
    )
    if clean in _DIVIDEND_PERIOD_RULE_BY_FY:
        ay = "2023-24" if clean == "2022-23" else "2026-27"
        return f"{base} Checked against the notified Form ITR-2 for AY {ay}."
    return (
        f"{base} The notified Form ITR-2 for FY {clean} was not checked; the periods follow the "
        "checked AY 2023-24 and AY 2026-27 forms and are not verified for this year."
    )


_FY_RE = re.compile(r"^(\d{4})-(\d{2})$")

# ----------------------------------------------------------------------------------------------
# One dated rule table (issue #23). Every tax row points at rule ids; the Tax page, the CSV
# exports, the Web API and MCP all print the same sentence from here.
# Evidence levels match docs/tax-rules.md: verified | supported | unverified.
# ----------------------------------------------------------------------------------------------

EVIDENCE_LABELS = {
    "verified": "Verified",
    "supported": "Based on secondary sources",
    "unverified": "Not verified",
}
_EVIDENCE_ORDER = {"verified": 0, "supported": 1, "unverified": 2}

# The latest date on which docs/tax-rules.md was checked (see its "Checked." lines).
# The footer date is taken from here and nowhere else, including the frontend.
RULES_CHECKED_ON = date(2026, 12, 26)
TAX_FOOTER = (
    "Estimate, not tax advice. Rules checked against published sources on "
    f"{RULES_CHECKED_ON.isoformat()}. Not reviewed by a tax professional."
)
RULES_DISCLAIMER = TAX_FOOTER

# The FY 2024-25 exemption-order reading is about the allocation of the single exemption across
# the 10% and 12.5% sides, not about any one sale.  It is attached to the exemption and estimated
# tax figures only when both sides have net gains left after losses and the exemption runs out.
EXEMPTION_ORDER_RULE_ID = "ltcg_112a_exemption_order_fy2024_25"
EXEMPTION_ORDER_NOTE = (
    "Not verified: the law does not say whether the \u20b91,25,000 exemption for FY 2024-25 is set "
    "against the 10% (before 23 July 2024) gains or the 12.5% gains first. Chavanni sets it "
    "against the 10% gains first, which does not understate tax "
    "(docs/tax-rules.md#section-112a-exemption)."
)


@dataclass(frozen=True, slots=True)
class TaxRule:
    """One dated rule entry. `from_date`/`to_date` are transfer dates, both inclusive."""

    id: str
    section_1961: str | None
    section_2025: str | None
    from_date: date | None
    to_date: date | None
    rate: str | None
    evidence: str  # verified | supported | unverified
    anchor: str  # anchor in docs/tax-rules.md (without '#')
    sentence: str  # one plain-language sentence
    assumptions: tuple[str, ...] = ()
    unsupported: bool = False  # the app does not implement this rule (e.g. indexation)


_FIFO_ASSUMPTION = (
    "FIFO within each demat account, and the contract-note (trade) date is the date of transfer."
)
_GAIN_ASSUMPTION = (
    "Gain is sale proceeds less selling expenses and cost with purchase fees; STT is not deducted."
)
_HOLDING_ASSUMPTION = (
    "Holding period counts from the contract-note purchase date (or the split date for a gain on split shares)."
)

_RULES: tuple[TaxRule, ...] = (
    TaxRule(
        "stcg_111a_pre_2024", "111A", None, date(2017, 4, 1), date(2024, 7, 22), "15%",
        "verified", "section-111a-stcg",
        "Short-term gains on listed equity, equity-oriented fund units and business-trust units are taxed at 15% for transfers before 23 July 2024.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "stcg_111a_from_2024", "111A", "196", date(2024, 7, 23), None, "20%",
        "verified", "section-111a-stcg",
        "Short-term gains on listed equity, equity-oriented fund units and business-trust units are taxed at 20% for transfers on or after 23 July 2024.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "ltcg_112a_fy2017_18", "10(38)", None, date(2017, 4, 1), date(2018, 3, 31), "exempt",
        "verified", "section-112a-exemption",
        "Long-term gains on STT-paid listed equity and equity-oriented fund units are exempt under s.10(38) for transfers up to 31 March 2018.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "ltcg_112a_pre_2024", "112A", None, date(2018, 4, 1), date(2024, 7, 22), "10% above the annual exemption",
        "verified", "section-112a-exemption",
        "Long-term gains on STT-paid listed equity and equity-oriented fund units are taxed at 10% above the annual exemption for transfers before 23 July 2024.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "ltcg_112a_from_2024", "112A", "198", date(2024, 7, 23), None, "12.5% above the annual exemption",
        "verified", "section-112a-exemption",
        "Long-term gains on STT-paid listed equity and equity-oriented fund units are taxed at 12.5% above the annual exemption for transfers on or after 23 July 2024.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "ltcg_112a_exemption_old", "112A", None, date(2018, 4, 1), date(2024, 3, 31), "first ₹1,00,000 per year exempt",
        "verified", "section-112a-exemption",
        "The first ₹1,00,000 of long-term equity gains per person per year is exempt for FY 2018-19 to FY 2023-24.",
        ("The annual exemption applies per PAN to gains left after losses are set off.",),
    ),
    TaxRule(
        "ltcg_112a_exemption_fy2024_25", "112A", None, date(2024, 4, 1), date(2025, 3, 31), "first ₹1,25,000 for the whole year exempt",
        "verified", "section-112a-exemption",
        "The annual exemption is ₹1,25,000 for the whole of FY 2024-25, applied to gains before and after 23 July 2024 together.",
        ("The annual exemption applies per PAN to gains left after losses are set off.",),
    ),
    TaxRule(
        "ltcg_112a_exemption_order_fy2024_25", "112A", None, date(2024, 4, 1), date(2025, 3, 31), "set against the 10% part first",
        "unverified", "section-112a-exemption",
        "In FY 2024-25 the ₹1,25,000 exemption is set against the 10% (before 23 July 2024) gains first, which does not understate tax.",
        ("The law does not say which rate side of the FY 2024-25 split the exemption is set against first.",),
    ),
    TaxRule(
        "ltcg_112a_exemption_new", "112A", "198", date(2025, 4, 1), None, "first ₹1,25,000 per year exempt",
        "verified", "section-112a-exemption",
        "The first ₹1,25,000 of long-term equity gains per person per year is exempt from FY 2025-26 onward.",
        ("The annual exemption applies per PAN to gains left after losses are set off.",),
    ),
    TaxRule(
        "holding_12m", "2(42A)", "2(101)", date(2017, 4, 1), None, "long-term after more than 12 months",
        "verified", "holding-periods",
        "A listed security, an equity-oriented fund unit (listed or not), a UTI unit or a zero-coupon bond is long-term when held for more than 12 months.",
        (),
    ),
    TaxRule(
        "holding_listed_unit_pre_2024", "2(42A)", None, date(2017, 4, 1), date(2024, 7, 22), "long-term after more than 36 months",
        "verified", "holding-periods",
        "A listed unit that is not equity-oriented is long-term only after 36 months for transfers before 23 July 2024.",
        (),
    ),
    TaxRule(
        "holding_listed_unit_from_2024", "2(42A)", "2(101)", date(2024, 7, 23), None, "long-term after more than 12 months",
        "supported", "holding-periods",
        "A listed unit that is not equity-oriented is long-term after 12 months for transfers from 23 July 2024.",
        (),
    ),
    TaxRule(
        "holding_listed_unit_same_result", "2(42A)", "2(101)", date(2024, 7, 23), None,
        "12 months or less short-term; more than 24 months long-term",
        "verified", "holding-periods",
        "A listed unit that is not equity-oriented sold from 23 July 2024 is short-term at 12 months or less and long-term after more than 24 months under both the Supported 12-month reading and the general 24-month period, so the result does not depend on the Supported reading.",
        (),
    ),
    TaxRule(
        "holding_unlisted_pre_2024", "2(42A)", None, date(2017, 4, 1), date(2024, 7, 22), "long-term after more than 36 months",
        "verified", "holding-periods",
        "Unlisted fund units and bonds are long-term only after 36 months for transfers before 23 July 2024.",
        (),
    ),
    TaxRule(
        "holding_unlisted_from_2024", "2(42A)", "2(101)", date(2024, 7, 23), None, "long-term after more than 24 months",
        "verified", "holding-periods",
        "Unlisted fund units and bonds are long-term after 24 months for transfers from 23 July 2024.",
        (),
    ),
    TaxRule(
        "holding_sgb_listed", "2(42A)", "2(101)", date(2017, 4, 1), None, "long-term after more than 12 months",
        "unverified", "holding-periods",
        "A gold bond held in demat is treated as listed, so it is long-term after 12 months.",
        ("The form of holding decides whether the bond counts as listed.",),
    ),
    TaxRule(
        "holding_sgb_not_listed_pre_2024", "2(42A)", "2(101)", date(2017, 4, 1), date(2024, 7, 22), "long-term after more than 36 months",
        "unverified", "holding-periods",
        "A gold bond held only as an RBI certificate, or whose form of holding is not known, is treated as not listed, so it is long-term only after 36 months before 23 July 2024.",
        ("A bond held in a demat account is treated as listed; a purchase recorded as a buy or a sale on the exchange also counts as demat.",),
    ),
    TaxRule(
        "holding_sgb_not_listed", "2(42A)", "2(101)", date(2017, 4, 1), None, "treated as not listed; s.50AA / s.76 from 23 July 2024",
        "unverified", "holding-periods",
        "A gold bond held only as an RBI certificate, or whose form of holding is not known, is treated as not listed; a taxable redemption from 23 July 2024 is short-term under s.50AA / s.76.",
        ("A bond held in a demat account is treated as listed; a purchase recorded as a buy or a sale on the exchange also counts as demat.",),
    ),
    TaxRule(
        "holding_split_gain", "2(42A)", "2(101)", date(2017, 4, 1), None, "counted from the split date",
        "unverified", "corporate-actions-and-transfers",
        "For split shares sold at a gain, the holding period counts from the split date because no allotment date is recorded.",
        ("The split date is the ex-date of the latest split or consolidation.",),
    ),
    TaxRule(
        "holding_split_loss", "2(42A)", "2(101)", date(2017, 4, 1), None, "keeps the original purchase date",
        "unverified", "corporate-actions-and-transfers",
        "For split shares sold at a loss or break-even, the holding period keeps the original purchase date, though in some years the other reading gives more tax.",
        ("The gain or loss is decided from the actual cost before any 31-Jan-2018 value.",),
    ),
    TaxRule(
        "holding_undated_units", "2(42A)", "2(101)", date(2017, 4, 1), None,
        "part of the sale unknown until the purchase date is entered",
        "unverified", "corporate-actions-and-transfers",
        "When units with an unknown purchase date may have been older than the dated lots sold, the part of the sale they could have filled is shown as unknown and left out of tax until the date is entered.",
        ("No Act, Rule or circular says how to show a sale whose FIFO order depends on an unknown purchase date.",),
    ),
    TaxRule(
        "holding_guessed_class", "2(42A)", "2(101)", date(2017, 4, 1), None, "class with more tax",
        "unverified", "fund-classifier",
        "When a fund's tax class is a guess, the class with more tax is used at a gain and a loss after 12 months is counted as a long-term capital loss that can be set off only against long-term gains.",
        ("A guessed class is settled from the fund's AMFI category or a manual choice once known.",),
    ),
    TaxRule(
        "holding_foreign_share", "2(42A)", "2(101)", date(2024, 7, 23), None, "long-term after more than 24 months",
        "verified", "foreign-shares-and-dividends",
        "A foreign company's share is not listed on a recognised stock exchange in India, so it is long-term when held for more than 24 months.",
        ("A depositary receipt (ADR or GDR) is treated as a foreign company share.",),
    ),
    TaxRule(
        "foreign_sale_rate", None, None, date(2024, 7, 23), None, "SBI TT buying rate, month-end before the sale",
        "verified", "foreign-shares-and-dividends",
        "Foreign sale proceeds and selling expenses are converted at the SBI TT buying rate on the last day of the month before the sale (Rule 115 up to FY 2025-26, Rule 206 from tax year 2026-27).",
        ("When SBI published no rate on that day, the last rate in the seven days before it is used.",),
    ),
    TaxRule(
        "foreign_cost_rate", None, None, date(2024, 7, 23), None, "SBI TT buying rate, month-end before the purchase",
        "unverified", "foreign-shares-and-dividends",
        "What you paid for a foreign share is converted at the month-end rate before the purchase, because the rules don't clearly say which rate to use.",
        ("Another common method converts the whole foreign-currency gain at the month-end rate before the sale; the tax pack shows it too.",),
    ),
    TaxRule(
        "employee_share_cost", "49(2AA)", "73 Table Sl. 4", date(2024, 7, 23), None, "value taxed as salary",
        "verified", "foreign-shares-and-dividends",
        "The cost of an RSU or ESPP share is the full market value your employer used for salary tax.",
        ("The rupee value per share is the one you entered.",),
    ),
    TaxRule(
        "employee_share_cost_month_end", "49(2AA)", "73 Table Sl. 4", date(2024, 7, 23), None, "market value at the month-end rate",
        "unverified", "foreign-shares-and-dividends",
        "Without your employer's rupee value, the cost of an RSU or ESPP share is its market value on the vest or purchase date at the month-end rate before it.",
        ("Enter the rupee value per share your employer used for salary tax to replace this figure.",),
    ),
    TaxRule(
        "foreign_same_day", "43(5)", "66(31)", date(2024, 7, 23), None, "capital gain",
        "unverified", "foreign-shares-and-dividends",
        "A foreign share bought and sold on the same day is a capital gain, not speculation, because the shares are delivered, and a loss on it is not set off.",
        ("Sales on the vest or ESPP purchase day are ordinary capital gains or losses.",),
    ),
    TaxRule(
        "foreign_share_by_hand", None, None, None, None, "work this out by hand",
        "unverified", "foreign-shares-and-dividends",
        "Foreign ETFs and funds, foreign shares sold before 23 July 2024, and foreign gains of anyone not resident and ordinarily resident that year are left out of totals for you to work out by hand.",
        (),
    ),
    TaxRule(
        "foreign_dividend_rate", None, None, None, None, "SBI TT buying rate, month-end before payment",
        "verified", "foreign-shares-and-dividends",
        "A foreign dividend, before foreign tax, is converted at the SBI TT buying rate on the last day of the month before it was declared, distributed or paid (Rule 115 up to FY 2025-26, Rule 206 from tax year 2026-27).",
        ("When SBI published no rate on that day, the last rate in the seven days before it is used.",),
    ),
    TaxRule(
        "foreign_dividend_payment_date", None, None, None, None, "payment date used",
        "unverified", "foreign-shares-and-dividends",
        "The payment date decides a foreign dividend's rate, because the date it was declared is not recorded.",
        (),
    ),
    TaxRule(
        "foreign_tax_rate", None, None, None, None, "SBI TT buying rate, month-end before the tax",
        "verified", "foreign-shares-and-dividends",
        "Foreign tax is converted at the SBI TT buying rate on the last day of the month before it was paid or deducted (Rule 128 up to FY 2025-26, Rule 76 from tax year 2026-27).",
        ("Foreign tax is shown but no Foreign Tax Credit is worked out.",),
    ),
    TaxRule(
        "schedule_fa_rates", None, None, None, None, "SBI TT buying rate on each figure's own day",
        "verified", "schedule-fa-and-foreign-tax-worksheets",
        "In Schedule FA, the first value uses the SBI TT buying rate of the purchase date, the highest value that of the day it was highest, and the closing value that of 31 December.",
        ("When SBI published no rate on that day, the last rate in the seven days before it is used.",),
    ),
    TaxRule(
        "schedule_fa_income_rate", None, None, None, None, "SBI TT buying rate on 31 December",
        "unverified", "schedule-fa-and-foreign-tax-worksheets",
        "Dividends and sale proceeds in Schedule FA use the rate of 31 December, which the department's notes don't say outright.",
        ("Other guides use the rate of each payment's own day, so that rupee figure is given too.",),
    ),
    TaxRule(
        "schedule_fa_highest_value", None, None, None, None, "highest in dollars, then converted",
        "unverified", "schedule-fa-and-foreign-tax-worksheets",
        "The highest value in Schedule FA is found in dollars from daily closing prices and then converted.",
        ("The highest rupee value can fall on another day.",),
    ),
    TaxRule(
        "foreign_tax_accountant", None, "Rule 76(16)", date(2026, 4, 1), None, "foreign tax of ₹1,00,000 or more",
        "verified", "schedule-fa-and-foreign-tax-worksheets",
        "An accountant must verify Form 44 when the foreign tax paid for a tax year is ₹1,00,000 or more.",
        (),
    ),
    TaxRule(
        "gift_or_inheritance", "47(iii), 49(1)", "70(1)(b), 73 Table Sl. 1", date(2017, 4, 1), None,
        "previous owner's cost and holding period",
        "verified", "corporate-actions-and-transfers",
        "A gift or inheritance keeps the previous owner's cost and holding period; the app does not work out clubbing of income from gifts to a spouse or minor child, so check whether it applies to your case.",
        (
            "The statement amount and date are not the previous owner's cost or purchase date; until entered they stay unknown.",
            "The app does not work out clubbing of income from gifts to a spouse or minor child; check whether it applies to your case.",
        ),
    ),
    TaxRule(
        "share_merger", "47(vii), 49(2)", "70(1)(f), 73 Table Sl. 2", date(2017, 4, 1), None,
        "cost of the old shares and the time held",
        "verified", "corporate-actions-and-transfers",
        "Shares received in a merger of an Indian company paid in its shares keep the old shares' cost and holding period.",
        ("The merger ratio is the new shares received for the old shares held; the total cost stays the same to the paisa.",),
    ),
    TaxRule(
        "share_demerger", "47(vid), 49(2C)-(2D)", "70(1)(k), 73 Table Sl. 14-15", date(2017, 4, 1), None,
        "old cost x share of net book value transferred; old cost falls by the same amount",
        "verified", "corporate-actions-and-transfers",
        "Shares received in a demerger get the old cost multiplied by the share of cost entered, and the old shares' cost falls by that amount; the holding period includes the old shares' period.",
        ("The demerger ratio and cost share come from the company's announcement; the app does not guess them.",),
    ),
    TaxRule(
        "fmv_2018_merger_demerger", "55(2)(ac)", "90(7)-(8)", date(2018, 4, 1), None,
        "not verified: merger moves the 31-Jan-2018 total; demerger splits it by the cost share",
        "unverified", "corporate-actions-and-transfers",
        "Not verified: how the 31-Jan-2018 value maps after a merger or demerger is not stated in the law; the app moves the whole value total in a merger and splits it by the same share as the cost in a demerger, so the value exists once.",
        ("No official source states how the 31-Jan-2018 value maps onto the resulting company's shares; a demerger never doubles the value.",),
    ),
    TaxRule(
        "own_account_transfer", None, None, date(2017, 4, 1), None,
        "cost and holding period kept",
        "unverified", "corporate-actions-and-transfers",
        "A move between your own accounts keeps the original cost and holding period.",
        ("No official tax rule settles moves between your own accounts; keeping the original cost and date does not invent a new acquisition.",),
    ),
    TaxRule(
        "fund_scheme_merger", "47(xviii), (xix)", "70(1)(zj), (zk)", date(2017, 4, 1), None,
        "cost of the old units and the time held",
        "verified", "corporate-actions-and-transfers",
        "Units received in a mutual fund scheme merger keep the old units' cost and holding period.",
        ("The merger ratio is the units received divided by the old units given up.",),
    ),
    TaxRule(
        "segregated_cost_not_split", "73 Table Sl. 11-12", "2(101)(c)(B)(X)", date(2017, 4, 1), None,
        "not verified: main fund's cost not reduced by segregated units' NAV share",
        "unverified", "corporate-actions-and-transfers",
        "Not verified: part of the main fund's cost belongs to the segregated portfolio units; the app does not split the cost by NAV yet, so the main fund's cost is shown as not verified.",
        ("The main fund's cost has not been reduced by the segregated units' share of the old cost.",),
    ),
    TaxRule(
        "grandfathering_112a", "55(2)(ac)", "90(7)-(8)", date(2018, 4, 1), None, "higher of actual cost and the lower of 31-Jan-2018 value and sale value",
        "verified", "grandfathering-31-jan-2018",
        "For equity acquired before 1 February 2018, cost is the higher of actual cost and the lower of the 31-Jan-2018 fair market value and the sale value.",
        ("The 31-Jan-2018 value comes from the exchange price list, the fund's NAV or your own entry; the sale value is used when it is lower.",),
    ),
    TaxRule(
        "grandfathering_112a_dual_listing", "55(2)(ac)", "90(7)-(8)", date(2018, 4, 1), None, "lower of the NSE and BSE highs",
        "unverified", "grandfathering-31-jan-2018",
        "For a share listed on both NSE and BSE the app uses the lower of the two highest prices of 31 January 2018, which does not understate tax, because no official source says which exchange to use.",
        (),
    ),
    TaxRule(
        "ltcg_112_pre_2024_indexed", "112", None, date(2017, 4, 1), date(2024, 7, 22), "20% after indexation, capped at 10% of the unindexed gain for listed securities other than units",
        "verified", "section-112-ltcg",
        "Long-term gains on other assets are taxed at 20% after indexation for transfers before 23 July 2024, with tax capped at 10% of the unindexed gain for listed securities other than units.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
        unsupported=True,
    ),
    TaxRule(
        "ltcg_112_pre_2024_later_sgb_listed", "112", None, date(2017, 4, 1), date(2024, 7, 22), "10% of the unindexed gain",
        "unverified", "section-112-ltcg",
        "For a listed gold bond of a series notified after the 2015 Scheme, no indexation applies and tax is 10% of the unindexed gain.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "ltcg_112_pre_2024_later_sgb_unlisted", "112", None, date(2017, 4, 1), date(2024, 7, 22), "20% of the unindexed gain",
        "unverified", "section-112-ltcg",
        "For a gold bond of a series notified after the 2015 Scheme that is treated as not listed, no indexation applies and tax is 20% of the unindexed gain.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "ltcg_112_pre_2024_sgb_series_unknown", "112", None, date(2017, 4, 1), date(2024, 7, 22), "no indexation assumed",
        "unverified", "section-112-ltcg",
        "For a gold bond whose series cannot be identified, no indexation is assumed, which is the reading that does not understate tax.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "ltcg_112_from_2024", "112", "197", date(2024, 7, 23), None, "12.5% without indexation",
        "verified", "section-112-ltcg",
        "Long-term gains on other assets are taxed at 12.5% without indexation for transfers on or after 23 July 2024.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "stcg_50aa", "50AA", "76", date(2023, 4, 1), None, "slab rate",
        "verified", "section-50aa-specified-mutual-fund",
        "Specified mutual fund units acquired on or after 1 April 2023, market-linked debentures, and unlisted bonds from 23 July 2024 are always short-term and taxed at slab rates.",
        ("The fund's class comes from its AMFI category or a manual choice; a guess is marked not verified.",),
    ),
    TaxRule(
        "stcg_slab", None, None, date(2017, 4, 1), None, "slab rate",
        "verified", "section-112-ltcg",
        "Short-term gains on other assets are taxed at your slab rate.",
        (_FIFO_ASSUMPTION, _GAIN_ASSUMPTION, _HOLDING_ASSUMPTION),
    ),
    TaxRule(
        "sgb_exempt_2015_pre_2026", "47(viic)", None, date(2017, 4, 1), date(2026, 3, 31), "exempt",
        "verified", "sgb-redemption-exemption",
        "Before 1 April 2026, redemption by an individual of a gold bond issued under the 2015 Scheme is exempt, whatever the holding period or how the bond was acquired.",
        ("Only series 2015-I is treated as the Sovereign Gold Bond Scheme, 2015.",),
    ),
    TaxRule(
        "sgb_exempt_issue_to_maturity", None, "70(1)(x)", date(2026, 4, 1), None, "exempt only from original issue to maturity",
        "verified", "sgb-redemption-exemption",
        "From 1 April 2026, redemption is exempt only for a gold bond held by the original subscriber from the date of original issue till maturity under the 2015 Scheme or a later scheme.",
        ("A change of holder breaks the exemption.",),
    ),
    TaxRule(
        "sgb_taxable_post_2026", None, "70(1)(x)", date(2026, 4, 1), None, "taxable",
        "verified", "sgb-redemption-exemption",
        "From 1 April 2026 a redemption is taxable unless the original subscriber held the bond from issue to maturity, so an early redemption, a bond bought on the exchange or after its issue date, or a bond whose first subscriber is not known is taxable.",
        ("An opening balance or transfer does not record who first subscribed, so the bond is treated as taxable.", "Redemption at maturity by an original subscriber is the only exempt case."),
    ),
    TaxRule(
        "sgb_taxable_later_series_pre_2026", "47(viic)", None, date(2017, 4, 1), date(2026, 3, 31), "taxable, not verified",
        "unverified", "sgb-redemption-exemption",
        "Before 1 April 2026 the exemption names only the 2015 Scheme (series 2015-I), so redemption of a series notified later is treated as taxable and marked not verified.",
        (),
    ),
    TaxRule(
        "sgb_taxable_unknown_series_pre_2026", "47(viic)", None, date(2017, 4, 1), date(2026, 3, 31), "taxable, not verified",
        "unverified", "sgb-redemption-exemption",
        "Before 1 April 2026 a gold bond whose series is unknown is treated as taxable, the reading that does not understate tax.",
        (),
    ),
    TaxRule(
        "sgb_sale_taxable", None, None, date(2017, 4, 1), None, "taxable",
        "verified", "sgb-redemption-exemption",
        "A sale of a gold bond on the exchange is a transfer and is always taxable.",
        (),
    ),
    TaxRule(
        "before_fy2017_18_unchecked", None, None, None, date(2017, 3, 31), "not checked",
        "unverified", "which-act-applies",
        "Sales before 1 April 2017 are outside the checked rule table, so the app keeps its general estimate and marks the result not verified.",
        ("No checked Indian tax rules exist in the app for FY 2016-17 and earlier.",),
    ),
    TaxRule(
        "ltcg_112a_fy2017_18_loss_bar", "10(38)", None, date(2017, 4, 1), date(2018, 3, 31), "loss not set off or carried forward",
        "supported", "section-112a-exemption",
        "Long-term capital losses on STT-paid listed equity up to 31 March 2018 cannot be set off or carried forward, because the gains were exempt under s.10(38).",
        (),
    ),
    TaxRule(
        "sgb_loss_not_set_off_pre_2026", "47(viic)", None, date(2017, 4, 1), date(2026, 3, 31), "loss not set off or carried forward",
        "unverified", "sgb-redemption-exemption",
        "Before 1 April 2026 the exemption may apply to a redemption of a series other than 2015-I; if it does, the redemption is not a transfer, so a loss on it is not set off or carried forward.",
        (),
    ),
    TaxRule(
        "epf_interest_pre_2021_exempt", "10(11)", "Schedule II Sl. 4", date(2017, 4, 1), date(2021, 3, 31), "exempt",
        "verified", "epf-taxable-interest",
        "EPF interest credited before 1 April 2021 is exempt.",
        (),
    ),
    TaxRule(
        "other_interest_unverified", None, None, date(2017, 4, 1), None, "slab rate",
        "unverified", "dividends-and-interest",
        "Interest on an asset other than PPF, EPF or a Sovereign Gold Bond is treated as taxable at slab rates, but the app has no checked rule for this asset, so it is marked not verified.",
        (),
    ),
    TaxRule(
        "loss_set_off_order", "70, 71(3), 74", "108, 109(2), 111", date(2017, 4, 1), None, "losses before the exemption; lowest-taxed gains first",
        "unverified", "loss-set-off",
        "Losses are netted within the same term and rate first, then set against the lowest-taxed eligible gains first, as an assumption because the Act does not prescribe an order.",
        ("A short-term loss can be set off against any capital gain; a long-term loss only against long-term gains.",),
    ),
    TaxRule(
        "speculative_same_day", "43(5), 73", "66(31), 113", date(2017, 4, 1), None, "slab rate",
        "unverified", "intraday-speculative",
        "Same-day buys and sells of the same share or ETF in one account are matched first and treated as speculation income taxed at slab rates.",
        ("Same-day matching runs before FIFO and never crosses accounts or brokers.", "A speculation loss can be set off only against speculation profit."),
    ),
    TaxRule(
        "bonus_stripping", "94(8)", "175(9)-(10)", date(2017, 4, 1), None, "loss ignored and added to bonus cost",
        "unverified", "bonus-stripping",
        "A loss on original securities or units bought within three months before a bonus record date and sold within nine months after it while bonus units are still held is ignored and added to the bonus units' cost.",
        ("Spreading the ignored loss over bonus lots and the treatment of transfers is not settled by any source.",),
    ),
    TaxRule(
        "dividend_taxable_from_2020", None, None, date(2020, 4, 1), None, "slab rate",
        "verified", "dividends-and-interest",
        "Dividends from Indian companies and mutual fund income received on or after 1 April 2020 are taxable at slab rates.",
        ("The payer is identified from the instrument's Indian ISIN or AMFI code.",),
    ),
    TaxRule(
        "dividend_foreign_taxable", None, None, date(2017, 4, 1), None, "slab rate",
        "verified", "dividends-and-interest",
        "Dividends from foreign companies are taxable at slab rates in every year because s.10(34) covers only dividends referred to in s.115-O.",
        (),
    ),
    TaxRule(
        "dividend_exempt_10_34", "10(34)", None, date(2017, 4, 1), date(2020, 3, 31), "exempt",
        "verified", "dividends-and-interest",
        "Domestic-company dividends received before 1 April 2020 are exempt under s.10(34).",
        ("The payer is identified from the instrument's Indian ISIN or AMFI code.",),
    ),
    TaxRule(
        "dividend_exempt_10_35", "10(35)", None, date(2017, 4, 1), date(2020, 3, 31), "exempt",
        "verified", "dividends-and-interest",
        "Mutual fund income received before 1 April 2020 is exempt under s.10(35).",
        ("The payer is identified from the instrument's Indian ISIN or AMFI code.",),
    ),
    TaxRule(
        "dividend_115bbda", "115BBDA", None, date(2016, 4, 1), date(2020, 3, 31), "10% above ₹10,00,000 per PAN per year",
        "verified", "dividends-and-interest",
        "For domestic-company dividends received before 1 April 2020, the excess above ₹10,00,000 for one PAN in a financial year is taxable at 10% under s.115BBDA.",
        ("The threshold is applied per owner PAN and per financial year.",),
    ),
    TaxRule(
        "dividend_115bbda_applicability", "115BBDA", None, date(2016, 4, 1), date(2020, 3, 31), "not verified",
        "unverified", "dividends-and-interest",
        "Whether later amendments changed which persons s.115BBDA applies to was not checked, so the excess is marked not verified.",
        ("Accounts with no PAN share the allowance of the person who used most of it.",),
    ),
    TaxRule(
        "dividend_payer_unknown", None, None, date(2017, 4, 1), date(2020, 3, 31), "taxable, not verified",
        "unverified", "dividends-and-interest",
        "A pre-April-2020 dividend whose payer cannot be identified is treated as taxable, which does not understate tax.",
        (),
    ),
    TaxRule(
        "dividend_payer_unknown_from_2020", None, None, date(2020, 4, 1), None, "slab rate",
        "verified", "dividends-and-interest",
        "The payer of this dividend cannot be identified, but from 1 April 2020 a dividend is taxable at slab rates whoever paid it.",
        (),
    ),
    TaxRule(
        "sgb_interest_taxable", None, None, date(2017, 4, 1), None, "slab rate",
        "verified", "dividends-and-interest",
        "Interest on Sovereign Gold Bonds is taxable at slab rates and no exemption applies to it.",
        (),
    ),
    TaxRule(
        "ppf_interest_exempt", "10(11)", "Schedule II Sl. 3", date(2017, 4, 1), None, "exempt",
        "supported", "dividends-and-interest",
        "PPF interest is exempt; PPF is notified under s.10(11) and the continuing exemption under the 2019 Scheme rests on secondary sources.",
        (),
    ),
    TaxRule(
        "epf_interest_taxable", "10(11), 10(12), Rule 9D", "Schedule II Sl. 4, Rule 277", date(2021, 4, 1), None, "slab rate above the threshold",
        "verified", "epf-taxable-interest",
        "Interest on a person's own EPF contributions above ₹2,50,000 a year (₹5,00,000 where the employer contributes nothing) made on or after 1 April 2021 is taxable.",
        ("Only contributions from 1 April 2021 enter the taxable account.",),
    ),
    TaxRule(
        "epf_withdrawal_order", "10(12), Rule 9D", "Rule 277", date(2021, 4, 1), None, "non-taxable account first",
        "unverified", "epf-taxable-interest",
        "Withdrawals reduce the non-taxable account first, a reading the law does not settle that does not understate tax.",
        (),
    ),
    TaxRule(
        "epf_pan_limit", "10(12), Rule 9D", "Rule 277", date(2021, 4, 1), None, "one threshold across the person's EPF accounts",
        "unverified", "epf-taxable-interest",
        "One threshold is applied across all of a person's EPF accounts on record, a reading the law does not settle that does not understate tax.",
        (),
    ),
    TaxRule(
        "epf_interest_year_split", "10(12), Rule 9D", "Rule 277", date(2021, 4, 1), None, "credit-date fund year",
        "unverified", "epf-taxable-interest",
        "Interest credited in a later financial year is split using the credit date's fund year and account composition.",
        (),
    ),
    TaxRule(
        "dividend_periods_itr2_ay2023_24", "Schedule OS item 10", None,
        date(2022, 4, 1), date(2023, 3, 31), "five period columns",
        "verified", "dividend-periods",
        "Form ITR-2 for AY 2023-24, Schedule OS item 10, asks for dividends in five periods: up to 15 June, 16 June to 15 September, 16 September to 15 December, 16 December to 15 March, and 16 March to 31 March.",
        ("Form ITR-2, Schedule OS item 10 columns (i) to (v).",),
    ),
    TaxRule(
        "dividend_periods_itr2_ay2026_27", "Schedule OS item 10", None,
        date(2025, 4, 1), date(2026, 3, 31), "five period columns",
        "verified", "dividend-periods",
        "Form ITR-2 for AY 2026-27, Schedule OS item 10, asks for dividends in five periods: up to 15 June, 16 June to 15 September, 16 September to 15 December, 16 December to 15 March, and 16 March to 31 March.",
        ("Form ITR-2, Schedule OS item 10 columns (i) to (v).",),
    ),
    TaxRule(
        "dividend_periods_itr2_unchecked", "Schedule OS item 10", None, None, None, "not verified",
        "unverified", "dividend-periods",
        "The notified Form ITR-2 for this financial year was not checked; the five dividend periods follow the checked AY 2023-24 and AY 2026-27 forms and are not verified for this year.",
        (),
    ),
    TaxRule(
        "custom_asset_tax_by_hand", None, None, None, None, "work this out by hand",
        "unverified", "custom-assets-and-bonds",
        "The app has no checked tax rule for custom assets, bonds, or shares and ETFs not listed in India; each sale is listed with its cost, sale amount and gain where known and left out, to be worked out by hand.",
        ("No rate, holding period or exemption is applied by the app to these sales.",),
        unsupported=True,
    ),
    TaxRule(
        "listing_not_known_by_hand", None, None, None, None, "work this out by hand",
        "unverified", "custom-assets-and-bonds",
        "Chavanni does not know whether this share or ETF is listed in India; answer in Quality or Holdings, or work this sale out by hand.",
        ("No rate, holding period or exemption is applied by the app until the listing is known.",),
        unsupported=True,
    ),
)
TAX_RULES: dict[str, TaxRule] = {rule.id: rule for rule in _RULES}


def get_rule(rule_id: str) -> TaxRule:
    try:
        return TAX_RULES[rule_id]
    except KeyError as exc:
        raise KeyError(f"Unknown tax rule id: {rule_id!r}") from exc


def rules_for(rule_ids: tuple[str, ...] | list[str]) -> list[TaxRule]:
    return [get_rule(rid) for rid in rule_ids]


def _with_section_prefix(text: str | None) -> str | None:
    if not text:
        return None
    if text.startswith(("s.", "Schedule", "Rule", "IFOS")):
        return text
    return f"s.{text}"


def _bracket_pair(newer: str, older: str) -> str:
    """Put the 1961 label beside the 2025 one without nested parentheses."""
    if "(" in older or ")" in older:
        return f"{newer} [{older}]"
    return f"{newer} ({older})"


def rule_section_label(rule: TaxRule, fy: str | None = None) -> str | None:
    """Section label for a rule, showing the 2025 Act number with the 1961 Act's in brackets."""
    use_2025 = fy is not None and uses_2025_act(fy)
    if use_2025 and rule.section_2025:
        newer = _with_section_prefix(rule.section_2025)
        older = _with_section_prefix(rule.section_1961)
        return _bracket_pair(newer, older) if older else newer
    if rule.section_1961:
        return _with_section_prefix(rule.section_1961)
    return _with_section_prefix(rule.section_2025)


_SECTION_PAIRS: dict[str, tuple[str | None, str | None]] = {
    "111A": ("111A", "196"),
    "112": ("112", "197"),
    "112A": ("112A", "198"),
    "50AA": ("50AA", "76"),
    "10(38)": ("10(38)", None),
    "10(34)": ("10(34)", None),
    "10(35)": ("10(35)", None),
    "115BBDA": ("115BBDA", None),
    "10(11)": ("10(11)", "Schedule II Sl. 3"),
    "10(12)": ("10(12)", "Schedule II Sl. 4"),
    "47(viic)": ("47(viic)", "70(1)(x)"),
    "EXEMPT": (None, None),
    "SLAB": (None, None),
}


def section_label(section: str | None, fy: str | None) -> str | None:
    """Label for a row's section code: from tax year 2026-27 show 2025 Act number (1961 in brackets)."""
    if not section:
        return None
    if section == "EXEMPT":
        return "Exempt"
    if section == "SLAB":
        return "Slab rate"
    pair = _SECTION_PAIRS.get(section)
    if pair is None:
        return section
    older, newer = pair
    use_2025 = fy is not None and uses_2025_act(fy)
    if use_2025 and newer:
        new_lbl = _with_section_prefix(newer)
        old_lbl = _with_section_prefix(older)
        return _bracket_pair(new_lbl, old_lbl) if old_lbl else new_lbl
    return _with_section_prefix(older) if older else _with_section_prefix(newer)


def rule_evidence_for(rule_ids: tuple[str, ...] | list[str]) -> str | None:
    """Worst evidence level among the rules (unverified > supported > verified)."""
    if not rule_ids:
        return None
    levels = [get_rule(rid).evidence for rid in rule_ids]
    return max(levels, key=lambda level: _EVIDENCE_ORDER.get(level, 2))


def rules_payload(rule_ids: tuple[str, ...] | list[str], fy: str | None) -> list[dict[str, object]]:
    """The shared Web API / MCP rule objects, built from the one rule table."""
    out: list[dict[str, object]] = []
    for rule in rules_for(rule_ids):
        out.append(
            {
                "id": rule.id,
                "section_1961": _with_section_prefix(rule.section_1961),
                "section_2025": _with_section_prefix(rule.section_2025),
                "section_label": rule_section_label(rule, fy),
                "from_date": rule.from_date.isoformat() if rule.from_date else None,
                "to_date": rule.to_date.isoformat() if rule.to_date else None,
                "rate": rule.rate,
                "evidence": rule.evidence,
                "evidence_label": EVIDENCE_LABELS[rule.evidence],
                "anchor": f"docs/tax-rules.md#{rule.anchor}",
                "sentence": rule.sentence,
                "assumptions": list(rule.assumptions),
                "unsupported": rule.unsupported,
            }
        )
    return out


def rule_sentence(rule_id: str) -> str:
    return get_rule(rule_id).sentence


# One ordered list of what the estimated capital-gains tax leaves out (issue #23). Only the entries
# that can matter for the figures on the page are shown, using the same texts in API/MCP/CSV/UI.
ESTIMATE_OMISSION_ORDER: tuple[str, ...] = (
    "surcharge",
    "cess",
    "slab_gains",
    "brought_forward_capital_losses",
    "brought_forward_speculation_losses",
    "basic_exemption",
    "stt_conditions",
    "indexation_before_2024",
    "s10_38_loss_bar",
    "tds_advance_tax",
)
ESTIMATE_OMISSION_TEXTS: dict[str, str] = {
    "surcharge": "Surcharge not included.",
    "cess": "Health and education cess not included.",
    "slab_gains": (
        "Slab-rate gains not included (slab unknown): s.50AA/s.76(2), short-term non-equity "
        "and speculation income."
    ),
    "brought_forward_capital_losses": (
        "Brought-forward capital losses not set off (8-year carry-forward)."
    ),
    "brought_forward_speculation_losses": (
        "Brought-forward speculation losses not set off (4-year carry-forward)."
    ),
    "basic_exemption": (
        "Unused basic exemption not adjusted against equity STCG or LTCG."
    ),
    "stt_conditions": (
        "STT conditions for s.111A/s.196 and s.112A/s.198 not checked."
    ),
    "indexation_before_2024": (
        "Indexation before 23 Jul 2024 not applied; affected rows show an unindexed upper "
        "limit where valid."
    ),
    "s10_38_loss_bar": (
        "Long-term equity losses up to 31 March 2018 cannot be set off or carried forward."
    ),
    "tds_advance_tax": "TDS and advance tax not netted.",
}


def estimate_leaves_out(omission_ids: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    present = set(omission_ids)
    return tuple(
        ESTIMATE_OMISSION_TEXTS[oid] for oid in ESTIMATE_OMISSION_ORDER if oid in present
    )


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


def uses_2025_act(fy: str) -> bool:
    """Whether the Income-tax Act, 2025 and its rules and forms apply to this tax year."""
    return _fy_start_year(fy) >= 2026


@dataclass(frozen=True, slots=True)
class TaxRuleDecision:
    rule_version: str
    section: str  # 112A | 111A | 112 | 50AA | EXEMPT | SLAB
    term: str  # LTCG | STCG | EXEMPT
    rate_pct: Decimal | None  # None means slab rate
    holding_days: int
    ltcg_threshold_days: int
    # The date the holding period was counted from: the acquisition date, or the split date for a
    # gain on split shares (docs/tax-rules.md#corporate-actions-and-transfers, decision 1).
    holding_from: date
    # Set when the decision rests on a reading the docs mark "not verified".
    not_verified_note: str | None = None
    # Rule ids from the one rule table (issue #23), plus whether the app does not implement the rule.
    rule_ids: tuple[str, ...] = ()
    unsupported: bool = False
    # True when the figure is an upper limit because indexation was not applied.
    upper_limit: bool = False
    unsupported_note: str | None = None
    # Set when the sale cannot be worked out at all (for example an SGB maturity date is missing).
    incomplete_reason: str | None = None
    incomplete_note: str | None = None
    # A loss that is not set off or carried forward (unverified SGB redemption exemption).
    loss_not_set_off: bool = False

    @property
    def rule_evidence(self) -> str | None:
        return rule_evidence_for(self.rule_ids)


def equity_ltcg_exemption(fy: str) -> Decimal:
    """Annual per-PAN Section 112A exemption limit."""
    # See docs/tax-rules.md#section-112a-exemption
    start_year = _fy_start_year(fy)
    if start_year >= 2024:
        return EQUITY_LTCG_EXEMPTION_NEW
    return EQUITY_LTCG_EXEMPTION_OLD


def ltcg_112a_rate(fy: str) -> Decimal:
    """Rate on a new Section 112A gain booked in an FY (for FY 2024-25, from 23 Jul 2024)."""
    # See docs/tax-rules.md#section-112a-exemption
    if _fy_start_year(fy) >= 2024:
        return LTCG_112A_RATE_FROM_BUDGET_2024
    return LTCG_112A_RATE_BEFORE_BUDGET_2024


SGB_LISTED_NOTE = (
    "Not verified: a gold bond held in demat is treated as listed, so it is long-term after 12 "
    "months (docs/tax-rules.md#holding-periods)."
)
SGB_NOT_LISTED_NOTE = (
    "Not verified: this bond's form of holding is not known or is an RBI certificate, so it is "
    "treated as not listed (docs/tax-rules.md#holding-periods)."
)
SGB_LATER_SERIES_NOTE = (
    "Not verified: the exemption before 1 April 2026 names only the 2015 Scheme, so this series "
    "notified later is shown as taxable (docs/tax-rules.md#sgb-redemption-exemption)."
)
SGB_UNKNOWN_SERIES_NOTE = (
    "Not verified: this gold bond's series could not be identified, so it is shown as taxable, "
    "the reading that does not understate tax (docs/tax-rules.md#sgb-redemption-exemption)."
)
SGB_MATURITY_UNKNOWN_NOTE = (
    "Incomplete: this gold bond's issue or maturity date is not recorded, so whether the redemption "
    "is exempt for a bond held from issue to maturity cannot be worked out. Enter the bond's issue "
    "and maturity dates on its holding."
)
SGB_LOSS_NOT_SET_OFF_NOTE = (
    "Not verified: before 1 April 2026 the exemption may apply to this series; if it does, the "
    "redemption is not a transfer, so the loss is not set off or carried forward "
    "(docs/tax-rules.md#sgb-redemption-exemption)."
)
BEFORE_FY2017_18_NOTE = (
    "Not verified: the app has no checked tax rules for FY 2016-17 or earlier; this keeps the "
    "general estimate (docs/tax-rules.md#which-act-applies)."
)
SGB_REDEMPTION_FROM_2026 = date(2026, 4, 1)
# How late an original subscription may be recorded (a statement can show the credit some days later).
SGB_ISSUE_PRE_GRACE = timedelta(days=30)
SGB_ISSUE_ENTRY_GRACE = timedelta(days=7)


def _split_note(split_date: date, *, gain: bool, uses_2018_value: bool = True) -> str:
    """The "not verified" line for shares that went through a split or consolidation."""
    # See docs/tax-rules.md#corporate-actions-and-transfers, decision 1
    when = f"{split_date.day} {split_date:%b %Y}"
    if gain:
        text = (
            f"Not verified: split shares sold at a gain count as bought on the split date, {when} (the "
            "ex-date: no allotment date is recorded)."
        )
        if uses_2018_value and split_date > GRANDFATHERING_DATE:
            text += " The 31-Jan-2018 value does not apply."
    else:
        text = (
            "Not verified: split shares not sold at a gain (a loss or break-even) keep their original "
            f"purchase date. At a gain the term would run from the split, {when}; in some years the "
            "other reading gives more tax."
        )
    return f"{text} (docs/tax-rules.md#corporate-actions-and-transfers)"


def classify_foreign_share(
    *,
    acq_date: date,
    sell_date: date,
    gain: bool,
    split_date: date | None = None,
) -> TaxRuleDecision:
    """Classify a foreign company share sold on or after 23 July 2024.

    It is not listed on a recognised stock exchange in India, so it is long-term only after 24
    months and never falls under s.111A, s.112A or the 31-Jan-2018 value.
    See docs/tax-rules.md#foreign-shares-and-dividends
    """
    if sell_date < BUDGET_2024_CUTOFF:
        raise ValueError("Foreign shares sold before 23 July 2024 are worked out by hand.")
    rule_ids = ["holding_foreign_share"]
    note: str | None = None
    if split_date is not None:
        note = _split_note(split_date, gain=gain, uses_2018_value=False)
        rule_ids.append("holding_split_gain" if gain else "holding_split_loss")
        if gain:
            acq_date = max(acq_date, split_date)
    anniversary = add_months(acq_date, 24)
    long_term = sell_date > anniversary
    return TaxRuleDecision(
        rule_version=RULE_VERSION,
        section="112" if long_term else "SLAB",
        term="LTCG" if long_term else "STCG",
        rate_pct=LTCG_112_RATE_FROM_BUDGET_2024 if long_term else None,
        holding_days=(sell_date - acq_date).days,
        ltcg_threshold_days=(anniversary - acq_date).days,
        holding_from=acq_date,
        not_verified_note=note,
        rule_ids=("ltcg_112_from_2024" if long_term else "stcg_slab", *rule_ids),
    )


def lot_is_gain(*, sale: Decimal, sell_costs: Decimal, cost: Decimal) -> bool:
    """Is a sale (or an open lot at its market value) a gain? Above zero to the paisa, from actual cost.

    The one test for a closed sale (the Tax page) and an open lot (Holdings, Lots, MCP, harvesting and
    the alert), so a lot shows the term a sale today would get. It serves both split shares and a
    guessed fund class, whose term at a loss is decided differently. A gain of exactly zero is not a
    gain. It never uses the 31-Jan-2018 value: a lot split after 31 Jan 2018 gets no value at all, so
    nothing here depends on it. See docs/tax-rules.md#corporate-actions-and-transfers, decision 1, and
    docs/tax-rules.md#fund-classifier.
    """
    return to_paisa(sale) - to_paisa(sell_costs) - to_paisa(cost) > 0


def lot_is_loss(*, sale: Decimal, sell_costs: Decimal, cost: Decimal) -> bool:
    """Is a sale at a loss (below the actual cost, to the paisa)? Break-even is not a loss."""
    return to_paisa(sale) - to_paisa(sell_costs) - to_paisa(cost) < 0


def grandfathering_applies(acq_date: date, split_date: date | None) -> bool:
    """Was the lot acquired before 1 Feb 2018, so that the 31-Jan-2018 value can apply?

    Shares split after 31 Jan 2018 came into existence after it (docs/tax-rules.md, decision 1), so
    they get no value, at a gain or a loss. See docs/tax-rules.md#grandfathering-31-jan-2018.
    """
    return acq_date <= GRANDFATHERING_DATE and (split_date is None or split_date <= GRANDFATHERING_DATE)


def split_term_unknown_note(split_date: date) -> str:
    """Why a split lot has no term: it depends on whether the lot is at a gain, which is unknown."""
    # See docs/tax-rules.md#corporate-actions-and-transfers, decision 1
    when = f"{split_date.day} {split_date:%b %Y}"
    return (
        f"Not verified: these shares were split on {when}, so the term depends on whether they are "
        "sold at a gain, which is unknown without a price and a known cost "
        "(docs/tax-rules.md#corporate-actions-and-transfers)."
    )


def guessed_loss_long_note(sell_date: date) -> str:
    section = section_label("112", indian_fy(sell_date)) or "section 112"
    return (
        "Not verified: this fund's tax class is a guess. A loss or break-even on units held more than "
        f"12 months is counted as a long-term capital loss under {section}, not a short-term loss, "
        "because that is what it would be if the fund were equity-oriented; it can be set off only "
        "against long-term gains (docs/tax-rules.md#fund-classifier)."
    )
GUESSED_LOSS_SHORT_NOTE = (
    "Not verified: this fund's tax class is a guess. A loss on units held 12 months or less is "
    "short-term under every class (docs/tax-rules.md#fund-classifier)."
)


def guessed_term_unknown_note() -> str:
    """Why a guessed fund's open lot has no term: above 12 months the gain or loss decides it."""
    return (
        "Not verified: this fund's tax class is a guess, so after 12 months its term depends on "
        "whether it is sold at a gain or a loss, which is unknown without a price and a known cost "
        "(docs/tax-rules.md#fund-classifier)."
    )


_DEMAT_NUMBER_RE = re.compile(r"^(?:\d{16}|IN\d{14})$")


def account_holds_in_demat(
    account: object | None,
    ledger: object | None = None,
    instrument_id: int | None = None,
) -> bool:
    """Whether the form of holding is known to be demat.

    An account of kind `demat` alone proves nothing: hand/CSV entries are filed that way too.
    A real depository number (16 digits, or IN + 14 digits) or a CDSL/NSDL file row for this
    bond proves it; otherwise the careful certificate reading is kept.
    """
    if account is None or getattr(account, "kind", None) not in ("demat", "broker"):
        return False
    from chavanni.core.ledger.quality import normalize_demat_id

    if _DEMAT_NUMBER_RE.match(normalize_demat_id(str(getattr(account, "external_id", "") or ""))):
        return True
    if ledger is not None and instrument_id is not None:
        account_id = getattr(account, "id", None)
        events = getattr(ledger, "events", ())
        memo = getattr(ledger, "memo", None)
        cache_key = ("_demat_evidence_pairs", id(events), len(events))
        pairs = memo.get(cache_key) if isinstance(memo, dict) else None
        if pairs is None:
            pairs = set()
            for ev in events:
                detail = ev.detail if isinstance(ev.detail, dict) else {}
                if (
                    ev.source_kind in ("cas_cdsl", "cas_nsdl", "cdsl_dpc9")
                    or detail.get("demat_opening_balance")
                    or detail.get("cdsl_depository_txn")
                ):
                    pairs.add((ev.account_id, ev.instrument_id))
            if isinstance(memo, dict):
                memo[cache_key] = pairs
        return (account_id, instrument_id) in pairs
    return False


def _is_listed(
    *,
    kind: str,
    sell_event_type: str,
    lot_event_type: str,
    in_demat: bool | None = None,
) -> bool:
    """Is the asset a security listed on a recognised stock exchange?

    Shares and ETFs are. A bond bought or sold on the exchange has to be in demat, so it is listed,
    and a bond held in a demat account is listed. Any other bond (held only as an RBI certificate,
    or whose form of holding is not known) is treated as not listed. Fund units and everything else
    are not listed.
    """
    # See docs/tax-rules.md#holding-periods
    if kind in ("equity", "etf"):
        return True
    if kind == "sgb":
        if sell_event_type == "SELL" or lot_event_type == "BUY":
            return True
        # A real depository number or a CDSL/NSDL row proves the bond is held in demat.
        return in_demat is True
    return False


def _exemption_rule_id(sell_date: date) -> str:
    if sell_date >= date(2025, 4, 1):
        return "ltcg_112a_exemption_new"
    if sell_date >= date(2024, 4, 1):
        return "ltcg_112a_exemption_fy2024_25"
    return "ltcg_112a_exemption_old"


def _classify_before_fy2017_18(
    *,
    kind: str,
    scheme_basis: str,
    acq_date: date,
    sell_date: date,
    sell_event_type: str,
    lot_event_type: str,
    split_date: date | None,
    gain: bool | None,
    guessed: bool,
    in_demat: bool | None = None,
) -> TaxRuleDecision:
    """Keep main's general estimate for a sale before 1 April 2017, marked not verified."""
    split_note: str | None = None
    if split_date is not None:
        if gain is None:
            raise ValueError("A split lot needs to know whether the result is a gain.")
        split_note = _split_note(split_date, gain=gain)
        if gain:
            acq_date = max(acq_date, split_date)
    days = (sell_date - acq_date).days
    unchecked_note = _join_notes(BEFORE_FY2017_18_NOTE, split_note)
    # Main's estimate exempted a primary SGB redemption on every date.
    if kind == "sgb" and lot_event_type == "SGB_ISSUE" and sell_event_type == "REDEMPTION":
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="EXEMPT",
            term="EXEMPT",
            rate_pct=Decimal("0"),
            holding_days=days,
            ltcg_threshold_days=2922,
            holding_from=acq_date,
            rule_ids=("before_fy2017_18_unchecked",),
            not_verified_note=unchecked_note,
        )
    listed = _is_listed(
        kind=kind,
        sell_event_type=sell_event_type,
        lot_event_type=lot_event_type,
        in_demat=in_demat,
    )
    if kind == "sgb":
        unchecked_note = _join_notes(unchecked_note, SGB_LISTED_NOTE if listed else SGB_NOT_LISTED_NOTE)
    if guessed:
        if sell_date > add_months(acq_date, 12):
            if gain is None:
                raise ValueError("A guessed fund class needs to know whether the result is a gain.")
            if not gain:
                anniv = add_months(acq_date, 12)
                return TaxRuleDecision(
                    rule_version=RULE_VERSION,
                    section="112",
                    term="LTCG",
                    rate_pct=LTCG_112_RATE_BEFORE_BUDGET_2024,
                    holding_days=days,
                    ltcg_threshold_days=(anniv - acq_date).days,
                    holding_from=acq_date,
                    rule_ids=("before_fy2017_18_unchecked",),
                    not_verified_note=_join_notes(unchecked_note, guessed_loss_long_note(sell_date)),
                )
        elif gain is False:
            unchecked_note = _join_notes(unchecked_note, GUESSED_LOSS_SHORT_NOTE)
    equity_oriented = scheme_basis == "equity_oriented"
    if equity_oriented or (listed and kind == "sgb"):
        months = 12
    else:
        months = 36
    anniv = add_months(acq_date, months)
    threshold = (anniv - acq_date).days
    long_term = sell_date > anniv
    if equity_oriented:
        if long_term:
            return TaxRuleDecision(
                rule_version=RULE_VERSION,
                section="112A",
                term="LTCG",
                rate_pct=LTCG_112A_RATE_BEFORE_BUDGET_2024,
                holding_days=days,
                ltcg_threshold_days=threshold,
                holding_from=acq_date,
                rule_ids=("before_fy2017_18_unchecked",),
                not_verified_note=unchecked_note,
            )
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="111A",
            term="STCG",
            rate_pct=STCG_111A_RATE_BEFORE_BUDGET_2024,
            holding_days=days,
            ltcg_threshold_days=threshold,
            holding_from=acq_date,
            rule_ids=("before_fy2017_18_unchecked",),
            not_verified_note=unchecked_note,
        )
    if long_term:
        unsupported_note = (
            "Unsupported: indexation for this transfer before 23 July 2024 is not applied. "
            "20% of the unindexed gain is an upper limit. (docs/tax-rules.md#section-112-ltcg)"
        )
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="112",
            term="LTCG",
            rate_pct=LTCG_112_RATE_BEFORE_BUDGET_2024,
            holding_days=days,
            ltcg_threshold_days=threshold,
            holding_from=acq_date,
            rule_ids=("before_fy2017_18_unchecked",),
            not_verified_note=unchecked_note,
            unsupported=True,
            upper_limit=True,
            unsupported_note=unsupported_note,
        )
    return TaxRuleDecision(
        rule_version=RULE_VERSION,
        section="SLAB",
        term="STCG",
        rate_pct=None,
        holding_days=days,
        ltcg_threshold_days=threshold,
        holding_from=acq_date,
        rule_ids=("before_fy2017_18_unchecked",),
        not_verified_note=unchecked_note,
    )


def classify_disposal(
    *,
    kind: str,
    scheme_basis: str,
    acq_date: date,
    sell_date: date,
    sell_event_type: str,
    lot_event_type: str,
    split_date: date | None = None,
    gain: bool | None = None,
    guessed: bool = False,
    sgb_details: SgbDetails | None = None,
    loss: bool | None = None,
    in_demat: bool | None = None,
) -> TaxRuleDecision:
    """Classify a closed lot match under Indian Income-tax rules.

    Every rule id returned comes from the same decision as the section, rate and holding period
    (issue #23 fix round): equity-oriented funds and ETFs use the 12-month rule, s.50AA rows carry
    no holding-period rule, and a cited rule's dates cover the sale date. `loss` (or `gain=False`)
    marks a redemption loss that may be exempt under the unverified reading.
    """
    if sell_date < date(2017, 4, 1):
        return _classify_before_fy2017_18(
            kind=kind,
            scheme_basis=scheme_basis,
            acq_date=acq_date,
            sell_date=sell_date,
            sell_event_type=sell_event_type,
            lot_event_type=lot_event_type,
            split_date=split_date,
            gain=gain,
            guessed=guessed,
            in_demat=in_demat,
        )
    split_note: str | None = None
    if split_date is not None:
        if gain is None:
            raise ValueError("A split lot needs to know whether the result is a gain.")
        split_note = _split_note(split_date, gain=gain)
        if gain:
            acq_date = max(acq_date, split_date)
    days = (sell_date - acq_date).days
    post_budget_24 = sell_date >= BUDGET_2024_CUTOFF
    listed = _is_listed(
        kind=kind,
        sell_event_type=sell_event_type,
        lot_event_type=lot_event_type,
        in_demat=in_demat,
    )
    equity_oriented = scheme_basis == "equity_oriented"
    listed_unit = listed and (
        kind in ("etf", "mutual_fund") or (kind == "equity" and not equity_oriented)
    )
    is_loss = bool(loss) if loss is not None else (gain is False if gain is not None else False)
    not_verified_note: str | None = None
    sgb_extra_rule: str | None = None
    sgb_loss_rule: str | None = None
    loss_not_set_off = False
    if kind == "sgb":
        not_verified_note = SGB_LISTED_NOTE if listed else SGB_NOT_LISTED_NOTE
        if sell_event_type == "REDEMPTION":
            details = sgb_details
            series_2015 = details.is_2015_scheme if details is not None else None
            original_subscriber = lot_event_type == "SGB_ISSUE"
            if sell_date >= SGB_REDEMPTION_FROM_2026:
                if original_subscriber:
                    maturity = details.maturity_date if details is not None else None
                    issue = details.issue_date if details is not None else None
                    if maturity is None or issue is None:
                        return TaxRuleDecision(
                            rule_version=RULE_VERSION,
                            section="INCOMPLETE",
                            term="INCOMPLETE",
                            rate_pct=None,
                            holding_days=days,
                            ltcg_threshold_days=0,
                            holding_from=acq_date,
                            rule_ids=("sgb_exempt_issue_to_maturity",),
                            incomplete_reason="sgb_maturity_unknown",
                            incomplete_note=SGB_MATURITY_UNKNOWN_NOTE,
                        )
                    # Bonds are allotted on the issue date (subscription opens up to ~3 weeks
                    # earlier for some RBI tranches, e.g. 2018-19 Series I). Entries outside
                    # [-30d, +7d] of the tranche issue date cannot be an original subscription.
                    if (
                        sell_date < maturity
                        or acq_date < issue - SGB_ISSUE_PRE_GRACE
                        or acq_date > issue + SGB_ISSUE_ENTRY_GRACE
                    ):
                        sgb_extra_rule = "sgb_taxable_post_2026"
                    else:
                        return TaxRuleDecision(
                            rule_version=RULE_VERSION,
                            section="EXEMPT",
                            term="EXEMPT",
                            rate_pct=Decimal("0"),
                            holding_days=days,
                            ltcg_threshold_days=2922,
                            holding_from=acq_date,
                            rule_ids=("sgb_exempt_issue_to_maturity",),
                        )
                else:
                    sgb_extra_rule = "sgb_taxable_post_2026"
            else:
                if series_2015 is True:
                    return TaxRuleDecision(
                        rule_version=RULE_VERSION,
                        section="EXEMPT",
                        term="EXEMPT",
                        rate_pct=Decimal("0"),
                        holding_days=days,
                        ltcg_threshold_days=2922,
                        holding_from=acq_date,
                        rule_ids=("sgb_exempt_2015_pre_2026",),
                    )
                if series_2015 is False:
                    sgb_extra_rule = "sgb_taxable_later_series_pre_2026"
                    not_verified_note = _join_notes(not_verified_note, SGB_LATER_SERIES_NOTE)
                else:
                    sgb_extra_rule = "sgb_taxable_unknown_series_pre_2026"
                    not_verified_note = _join_notes(not_verified_note, SGB_UNKNOWN_SERIES_NOTE)
                if is_loss:
                    loss_not_set_off = True
                    sgb_loss_rule = "sgb_loss_not_set_off_pre_2026"
                    not_verified_note = _join_notes(not_verified_note, SGB_LOSS_NOT_SET_OFF_NOTE)
        else:
            sgb_extra_rule = "sgb_sale_taxable"
    not_verified_note = _join_notes(not_verified_note, split_note)

    guess_loss_note: str | None = None
    if guessed:
        over_12_months = sell_date > add_months(acq_date, 12)
        if over_12_months:
            if gain is None:
                raise ValueError("A guessed fund class needs to know whether the result is a gain.")
            if not gain:
                anniv = add_months(acq_date, 12)
                unsupported = not post_budget_24
                unsupported_note = None
                if unsupported:
                    unsupported_note = (
                        "Unsupported: indexation for this transfer before 23 July 2024 is not applied. "
                        "20% of the unindexed gain is an upper limit. (docs/tax-rules.md#section-112-ltcg)"
                    )
                fy2017_loss_bar = date(2017, 4, 1) <= sell_date <= date(2018, 3, 31)
                guess_rule_ids = [
                    "holding_guessed_class",
                    "ltcg_112_from_2024" if post_budget_24 else "ltcg_112_pre_2024_indexed",
                ]
                if fy2017_loss_bar:
                    guess_rule_ids.append("ltcg_112a_fy2017_18_loss_bar")
                return TaxRuleDecision(
                    rule_version=RULE_VERSION,
                    section="112",
                    term="LTCG",
                    rate_pct=(
                        LTCG_112_RATE_FROM_BUDGET_2024
                        if post_budget_24
                        else LTCG_112_RATE_BEFORE_BUDGET_2024
                    ),
                    holding_days=days,
                    ltcg_threshold_days=(anniv - acq_date).days,
                    not_verified_note=_join_notes(
                        split_note,
                        guessed_loss_long_note(sell_date),
                        (
                            "Not verified: in FY 2017-18 long-term losses of this kind cannot be "
                            "set off or carried forward; because the class is a guess, this loss "
                            "is not set off so the guess does not lower tax."
                            if fy2017_loss_bar
                            else None
                        ),
                    ),
                    holding_from=acq_date,
                    rule_ids=tuple(guess_rule_ids),
                    loss_not_set_off=fy2017_loss_bar,
                    unsupported=unsupported,
                    upper_limit=unsupported,
                    unsupported_note=unsupported_note,
                )
        elif gain is False:
            guess_loss_note = GUESSED_LOSS_SHORT_NOTE
    not_verified_note = _join_notes(not_verified_note, guess_loss_note)

    def with_sgb(ids: list[str]) -> tuple[str, ...]:
        if sgb_extra_rule:
            ids.append(sgb_extra_rule)
        if sgb_loss_rule:
            ids.append(sgb_loss_rule)
        return tuple(dict.fromkeys(ids))

    # Specified Mutual Fund acquired from 1 Apr 2023, and an unlisted bond redeemed from 23 Jul
    # 2024: always short-term, slab rate. No holding-period rule applies to the fund or bond; an
    # SGB keeps its unverified listed-status rule because that decides the s.50AA limb.
    sgb_not_listed = kind == "sgb" and not listed
    if (scheme_basis == "specified_mf" and acq_date >= SECTION_50AA_CUTOFF) or (
        sgb_not_listed and post_budget_24
    ):
        rule_ids = ["stcg_50aa"]
        if sgb_not_listed:
            rule_ids.append("holding_sgb_not_listed")
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="50AA",
            term="STCG",
            rate_pct=None,
            holding_days=days,
            ltcg_threshold_days=999999,
            not_verified_note=not_verified_note,
            holding_from=acq_date,
            rule_ids=with_sgb(rule_ids),
            loss_not_set_off=loss_not_set_off,
        )

    if equity_oriented or (listed and (kind == "sgb" or post_budget_24)):
        months = 12
    else:
        months = 24 if post_budget_24 and not listed else 36
    anniv = add_months(acq_date, months)
    threshold = (anniv - acq_date).days
    long_term = sell_date > anniv

    if split_date is not None and gain is not None:
        hold_rule = "holding_split_gain" if gain else "holding_split_loss"
    elif kind == "sgb":
        hold_rule = (
            "holding_sgb_listed"
            if listed
            else ("holding_sgb_not_listed" if post_budget_24 else "holding_sgb_not_listed_pre_2024")
        )
    elif equity_oriented:
        hold_rule = "holding_12m"
    elif listed_unit:
        if post_budget_24:
            # Only 12-24 months turn on the Supported 12-month reading for listed non-equity
            # units. Up to 12 months both readings are short-term, and over 24 months both are
            # long-term, so those results cite the general 24-month rule instead.
            over_12 = sell_date > add_months(acq_date, 12)
            over_24 = sell_date > add_months(acq_date, 24)
            hold_rule = (
                "holding_listed_unit_from_2024"
                if over_12 and not over_24
                else "holding_listed_unit_same_result"
            )
        else:
            hold_rule = "holding_listed_unit_pre_2024"
    elif listed:
        hold_rule = "holding_12m"
    else:
        hold_rule = "holding_unlisted_from_2024" if post_budget_24 else "holding_unlisted_pre_2024"

    if equity_oriented:
        if long_term:
            if date(2017, 4, 1) <= sell_date <= date(2018, 3, 31):
                if is_loss:
                    return TaxRuleDecision(
                        rule_version=RULE_VERSION,
                        section="10(38)",
                        term="EXEMPT",
                        rate_pct=Decimal("0"),
                        holding_days=days,
                        ltcg_threshold_days=threshold,
                        not_verified_note=not_verified_note,
                        holding_from=acq_date,
                        rule_ids=with_sgb(
                            [hold_rule, "ltcg_112a_fy2017_18", "ltcg_112a_fy2017_18_loss_bar"]
                        ),
                        loss_not_set_off=True,
                    )
                return TaxRuleDecision(
                    rule_version=RULE_VERSION,
                    section="10(38)",
                    term="EXEMPT",
                    rate_pct=Decimal("0"),
                    holding_days=days,
                    ltcg_threshold_days=threshold,
                    not_verified_note=not_verified_note,
                    holding_from=acq_date,
                    rule_ids=with_sgb([hold_rule, "ltcg_112a_fy2017_18"]),
                )
            charge_rule = "ltcg_112a_from_2024" if post_budget_24 else "ltcg_112a_pre_2024"
            rule_ids = [charge_rule, _exemption_rule_id(sell_date), hold_rule]
            return TaxRuleDecision(
                rule_version=RULE_VERSION,
                section="112A",
                term="LTCG",
                rate_pct=LTCG_112A_RATE_FROM_BUDGET_2024 if post_budget_24 else LTCG_112A_RATE_BEFORE_BUDGET_2024,
                holding_days=days,
                ltcg_threshold_days=threshold,
                not_verified_note=not_verified_note,
                holding_from=acq_date,
                rule_ids=with_sgb(rule_ids),
            )
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="111A",
            term="STCG",
            rate_pct=STCG_111A_RATE_FROM_BUDGET_2024 if post_budget_24 else STCG_111A_RATE_BEFORE_BUDGET_2024,
            holding_days=days,
            ltcg_threshold_days=threshold,
            not_verified_note=not_verified_note,
            holding_from=acq_date,
            rule_ids=with_sgb(
                ["stcg_111a_from_2024" if post_budget_24 else "stcg_111a_pre_2024", hold_rule]
            ),
            loss_not_set_off=loss_not_set_off,
        )

    if long_term:
        if post_budget_24:
            return TaxRuleDecision(
                rule_version=RULE_VERSION,
                section="112",
                term="LTCG",
                rate_pct=LTCG_112_RATE_FROM_BUDGET_2024,
                holding_days=days,
                ltcg_threshold_days=threshold,
                not_verified_note=not_verified_note,
                holding_from=acq_date,
                rule_ids=with_sgb(["ltcg_112_from_2024", hold_rule]),
                loss_not_set_off=loss_not_set_off,
            )
        if kind == "sgb":
            details = sgb_details
            series_2015 = details.is_2015_scheme if details is not None else None
            if series_2015 is not True:
                if series_2015 is False:
                    charge_rule = (
                        "ltcg_112_pre_2024_later_sgb_listed"
                        if listed
                        else "ltcg_112_pre_2024_later_sgb_unlisted"
                    )
                    rule_ids = [charge_rule, hold_rule]
                else:
                    charge_rule = (
                        "ltcg_112_pre_2024_later_sgb_listed"
                        if listed
                        else "ltcg_112_pre_2024_later_sgb_unlisted"
                    )
                    rule_ids = ["ltcg_112_pre_2024_sgb_series_unknown", charge_rule, hold_rule]
                return TaxRuleDecision(
                    rule_version=RULE_VERSION,
                    section="112",
                    term="LTCG",
                    rate_pct=Decimal("10") if listed else Decimal("20"),
                    holding_days=days,
                    ltcg_threshold_days=threshold,
                    not_verified_note=not_verified_note,
                    holding_from=acq_date,
                    rule_ids=with_sgb(rule_ids),
                    loss_not_set_off=loss_not_set_off,
                )
        cap_10 = listed and not listed_unit
        rate = Decimal("10") if cap_10 else Decimal("20")
        note = (
            "Unsupported: indexation for this transfer before 23 July 2024 is not applied. "
            + (
                "The 10% cap on the unindexed gain is an upper limit."
                if cap_10
                else "20% of the unindexed gain is an upper limit."
            )
            + " (docs/tax-rules.md#section-112-ltcg)"
        )
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="112",
            term="LTCG",
            rate_pct=rate,
            holding_days=days,
            ltcg_threshold_days=threshold,
            not_verified_note=not_verified_note,
            holding_from=acq_date,
            rule_ids=with_sgb(["ltcg_112_pre_2024_indexed", hold_rule]),
            unsupported=True,
            upper_limit=True,
            unsupported_note=note,
            loss_not_set_off=loss_not_set_off,
        )
    return TaxRuleDecision(
        rule_version=RULE_VERSION,
        section="SLAB",
        term="STCG",
        rate_pct=None,
        holding_days=days,
        ltcg_threshold_days=threshold,
        not_verified_note=not_verified_note,
        holding_from=acq_date,
        rule_ids=with_sgb(["stcg_slab", hold_rule]),
        loss_not_set_off=loss_not_set_off,
    )

def open_lot_term(
    *,
    kind: str,
    scheme_basis: str,
    acq_date: date,
    on_date: date,
    split_date: date | None = None,
    market_value: Decimal | None = None,
    cost: Decimal | None = None,
    guessed: bool = False,
    in_demat: bool | None = None,
) -> TaxRuleDecision | None:
    """Term an open lot would have if sold on `on_date`.

    Holdings, Lots, MCP, tax harvesting and the "turns long-term" alert all use this so that a lot
    shows the same term as the Tax page would give the same sale: it is `classify_disposal` for a
    market sale, where how the lot was acquired makes no difference.

    For a lot that went through a split (`split_date`), or a fund whose class is a guess, the term
    can depend on whether the sale would be a gain (`market_value` against `cost`, with fees, tested
    by `lot_is_gain`). Without a price (`market_value`), or with an unknown cost (`cost`), that is not
    known, so neither reading is stated and this returns None.
    """
    needs_gain = split_date is not None or (guessed and on_date > add_months(acq_date, 12))
    gain: bool | None = None
    if needs_gain:
        if market_value is None or cost is None:
            return None
        gain = lot_is_gain(sale=market_value, sell_costs=Decimal(0), cost=cost)
    elif guessed and market_value is not None and cost is not None:
        gain = lot_is_gain(sale=market_value, sell_costs=Decimal(0), cost=cost)
    return classify_disposal(
        kind=kind,
        scheme_basis=scheme_basis,
        acq_date=acq_date,
        sell_date=on_date,
        sell_event_type="SELL",
        lot_event_type="BUY",
        split_date=split_date,
        gain=gain,
        guessed=guessed,
        in_demat=in_demat,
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
    return format_inr(amount)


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
            ltcg_112a_label="Equity LTCG (exempt under s.10(38))",
            ltcg_112a_rate_label="Exempt under s.10(38)",
            ltcg_112a_exemption_label="Not applicable (exempt under s.10(38))",
            ltcg_112a_note=(
                "Long-term gains on listed equity and equity-oriented funds were exempt under "
                "s.10(38) up to 31 March 2018 and are shown as exempt. Long-term losses on them "
                "from 1 February to 31 March 2018 cannot be set off or carried forward and are left "
                "out of set-off. See docs/tax-rules.md#section-112a-exemption."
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

    # FY 2025-26 (1961 Act) and tax year 2026-27 onward (2025 Act section numbers shown with
    # the 1961 Act's in brackets, issue #23).
    stcg_rate = _pct(STCG_111A_RATE_FROM_BUDGET_2024)
    ltcg_rate = _pct(LTCG_112A_RATE_FROM_BUDGET_2024)
    l112_rate = _pct(LTCG_112_RATE_FROM_BUDGET_2024)
    exemption = _inr(EQUITY_LTCG_EXEMPTION_NEW)
    if start >= 2026:
        return TaxRateLabels(
            fy=clean,
            rule_version=RULE_VERSION,
            status="verified",
            rule_ref="docs/tax-rules.md",
            stcg_111a_label=f"Equity STCG: s.196 (s.111A) @ {stcg_rate}",
            stcg_111a_rate_label=stcg_rate,
            stcg_111a_note=(
                "Under the 2025 Act, s.196 (1961 Act s.111A) taxes short-term gains on listed "
                f"equity and equity-oriented funds at {stcg_rate}. See "
                "docs/tax-rules.md#section-111a-stcg."
            ),
            ltcg_112a_label=f"Equity LTCG: s.198 (s.112A) @ {ltcg_rate}",
            ltcg_112a_rate_label=ltcg_rate,
            ltcg_112a_exemption_label=exemption,
            ltcg_112a_note=(
                "Under the 2025 Act, s.198 (1961 Act s.112A) taxes long-term gains on listed "
                f"equity and equity-oriented funds at {ltcg_rate} above {exemption} per PAN per "
                "year. See docs/tax-rules.md#section-112a-exemption."
            ),
            ltcg_112_label=f"Other LTCG: s.197 (s.112) @ {l112_rate}",
            ltcg_112_rate_label=l112_rate,
            ltcg_112_note=(
                "Under the 2025 Act, s.197 (1961 Act s.112) taxes long-term gains outside "
                f"s.112A at {l112_rate} without indexation. See "
                "docs/tax-rules.md#section-112-ltcg."
            ),
            debt_50aa_label="Debt / specified funds: s.76 (s.50AA), slab rate",
            debt_50aa_note=(
                "Under the 2025 Act, s.76 (1961 Act s.50AA) makes specified mutual funds "
                "acquired on or after 1 April 2023, market-linked debentures and unlisted bonds "
                "from 23 July 2024 always short-term at slab rates. See "
                "docs/tax-rules.md#section-50aa-specified-mutual-fund."
            ),
        )
    return TaxRateLabels(
        fy=clean,
        rule_version=RULE_VERSION,
        status="verified",
        rule_ref="docs/tax-rules.md",
        stcg_111a_label=f"Equity STCG (111A @ {stcg_rate})",
        stcg_111a_rate_label=stcg_rate,
        stcg_111a_note=(
            "Short-term capital gains on listed equity and equity-oriented funds are taxed "
            f"at {stcg_rate} for transfers on or after 23 July 2024. See "
            "docs/tax-rules.md#section-111a-stcg."
        ),
        ltcg_112a_label=f"Equity LTCG (112A @ {ltcg_rate})",
        ltcg_112a_rate_label=ltcg_rate,
        ltcg_112a_exemption_label=exemption,
        ltcg_112a_note=(
            "Long-term capital gains on listed equity and equity-oriented funds are taxed "
            f"at {ltcg_rate} above {exemption} per PAN per year. See "
            "docs/tax-rules.md#section-112a-exemption."
        ),
        ltcg_112_label=f"Other LTCG (112 @ {l112_rate})",
        ltcg_112_rate_label=l112_rate,
        ltcg_112_note=(
            f"Long-term gains outside s.112A are taxed at {l112_rate} without indexation for "
            "transfers on or after 23 July 2024. See docs/tax-rules.md#section-112-ltcg."
        ),
        debt_50aa_label="Debt / 50AA (Slab)",
        debt_50aa_note=(
            "Gains on specified mutual funds acquired on or after 1 April 2023 are short-term "
            "and taxed at your slab rate; short-term gains on other debt assets are also at "
            "slab rate. See docs/tax-rules.md#section-50aa-specified-mutual-fund."
        ),
    )
