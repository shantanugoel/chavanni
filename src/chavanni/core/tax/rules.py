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
# The new "Specified Mutual Fund" definition (more than 65% in debt and money-market instruments)
# governs every transfer from FY 2025-26 on, whatever the purchase date. Before it, the old one
# (not more than 35% in domestic equity shares) applies.
# See docs/tax-rules.md#section-50aa-specified-mutual-fund
SPECIFIED_FUND_NEW_DEFINITION_FROM = date(2025, 4, 1)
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
    # The date the holding period was counted from: the acquisition date, or the split date for a
    # gain on split shares (docs/tax-rules.md#corporate-actions-and-transfers, decision 1).
    holding_from: date
    # Set when the decision rests on a reading the docs mark "not verified".
    not_verified_note: str | None = None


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
    "Not verified: a bond that was not bought on the exchange may be held only as an RBI "
    "certificate, which is treated as not listed (docs/tax-rules.md#holding-periods)."
)


def _split_note(split_date: date, *, gain: bool) -> str:
    """The "not verified" line for shares that went through a split or consolidation."""
    # See docs/tax-rules.md#corporate-actions-and-transfers, decision 1
    when = f"{split_date.day} {split_date:%b %Y}"
    if gain:
        text = (
            f"Not verified: split shares sold at a gain count as bought on the split date, {when} (the "
            "ex-date: no allotment date is recorded)."
        )
        if split_date > GRANDFATHERING_DATE:
            text += " The 31-Jan-2018 value does not apply."
    else:
        text = (
            "Not verified: split shares not sold at a gain (a loss or break-even) keep their original "
            f"purchase date. At a gain the term would run from the split, {when}; in some years the "
            "other reading gives more tax."
        )
    return f"{text} (docs/tax-rules.md#corporate-actions-and-transfers)"


def lot_is_gain(*, sale: Decimal, sell_costs: Decimal, cost: Decimal) -> bool:
    """Is a sale (or an open lot at its market value) a gain? Above zero to the paisa, from actual cost.

    The one test for a closed sale (the Tax page) and an open lot (Holdings, Lots, MCP, harvesting and
    the alert), so a lot shows the term a sale today would get. It serves both split shares and a
    guessed fund class, whose term at a loss is decided differently. A gain of exactly zero is not a
    gain. It never uses the 31-Jan-2018 value: a lot split after 31 Jan 2018 gets no value at all, so
    nothing here depends on it. See docs/tax-rules.md#corporate-actions-and-transfers, decision 1, and
    docs/tax-rules.md#fund-classifier.
    """
    paisa = Decimal("0.01")
    return sale.quantize(paisa) - sell_costs.quantize(paisa) - cost.quantize(paisa) > 0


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


GUESSED_LOSS_LONG_NOTE = (
    "Not verified: this fund's tax class is a guess. A loss or break-even on units held more than "
    "12 months is counted as a long-term capital loss (section 112), not a short-term loss, because "
    "that is what it would be if the fund were equity-oriented; it can be set off only against "
    "long-term gains (docs/tax-rules.md#fund-classifier)."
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


def _join_notes(*notes: str | None) -> str | None:
    kept = [n for n in notes if n]
    return " ".join(kept) if kept else None


def _sgb_redemption_exempt(*, kind: str, sell_event_type: str, lot_event_type: str) -> bool:
    """Redemption of a bond subscribed at issue is exempt. Differences 1 to 3 in the docs are #23."""
    # See docs/tax-rules.md#sgb-redemption-exemption
    return kind == "sgb" and lot_event_type == "SGB_ISSUE" and sell_event_type == "REDEMPTION"


def _is_listed(*, kind: str, sell_event_type: str, lot_event_type: str) -> bool:
    """Is the asset a security listed on a recognised stock exchange?

    Shares and ETFs are. A bond bought or sold on the exchange has to be in demat, so it is listed.
    Any other redeemed bond (subscribed at issue, or carried in as an opening balance or transfer)
    may be held only as an RBI certificate, so it is treated as not listed. Fund units and
    everything else are not listed.
    """
    # See docs/tax-rules.md#holding-periods
    if kind in ("equity", "etf"):
        return True
    if kind == "sgb":
        return sell_event_type == "SELL" or lot_event_type == "BUY"
    return False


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
) -> TaxRuleDecision:
    """Classify a closed lot match under Indian Income-tax rules.

    `kind` is the instrument's effective kind (`Instrument.effective_kind`): an ETF is often stored
    as `equity`. The holding period comes from three facts only: listed or not, unit or not, and
    equity-oriented or not (the table in docs/tax-rules.md#holding-periods).

    `split_date` is the ex-date of the latest split or consolidation the lot went through, if any.
    The law does not say when the holding period of split shares starts, so (not verified) the
    reading that does not understate tax is used: a **gain** counts from the split date, a **loss**
    keeps `acq_date`. `gain` says which one this is and is required when `split_date` is given;
    callers decide it from the actual cost, before any 31-Jan-2018 value.
    See docs/tax-rules.md#corporate-actions-and-transfers, decision 1.

    `guessed` says the fund's tax class is a guess. At a gain nothing changes (the guess is the class
    with more tax); a loss or break-even on units held more than 12 months is counted as a long-term
    capital loss under section 112, so it cannot be set off against short-term gains; 12 months or
    less stays a short-term loss under every class. `gain` decides that too, from the actual cost.
    See docs/tax-rules.md#fund-classifier.
    """
    split_note: str | None = None
    if split_date is not None:
        if gain is None:
            raise ValueError("A split lot needs to know whether the result is a gain.")
        split_note = _split_note(split_date, gain=gain)
        if gain:
            acq_date = max(acq_date, split_date)
    days = (sell_date - acq_date).days

    # Sovereign Gold Bonds: RBI maturity redemption of primary subscription is exempt
    # See docs/tax-rules.md#sgb-redemption-exemption
    if _sgb_redemption_exempt(kind=kind, sell_event_type=sell_event_type, lot_event_type=lot_event_type):
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="EXEMPT",
            term="EXEMPT",
            rate_pct=Decimal("0"),
            holding_days=days,
            ltcg_threshold_days=2922,
            holding_from=acq_date,
        )

    post_budget_24 = sell_date >= BUDGET_2024_CUTOFF
    listed = _is_listed(kind=kind, sell_event_type=sell_event_type, lot_event_type=lot_event_type)
    not_verified_note = None
    if kind == "sgb":
        not_verified_note = SGB_LISTED_NOTE if listed else SGB_NOT_LISTED_NOTE
    not_verified_note = _join_notes(not_verified_note, split_note)

    guess_loss_note: str | None = None
    if guessed:
        over_12_months = sell_date > add_months(acq_date, 12)
        if over_12_months:
            if gain is None:
                raise ValueError("A guessed fund class needs to know whether the result is a gain.")
            if not gain:
                anniv = add_months(acq_date, 12)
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
                    not_verified_note=_join_notes(split_note, GUESSED_LOSS_LONG_NOTE),
                    holding_from=acq_date,
                )
        elif gain is False:
            guess_loss_note = GUESSED_LOSS_SHORT_NOTE
    not_verified_note = _join_notes(not_verified_note, guess_loss_note)

    # Specified Mutual Fund acquired from 1 Apr 2023, and an unlisted bond transferred or redeemed
    # from 23 Jul 2024: always short-term, slab rate.
    # See docs/tax-rules.md#section-50aa-specified-mutual-fund
    if (scheme_basis == "specified_mf" and acq_date >= SECTION_50AA_CUTOFF) or (
        kind == "sgb" and not listed and post_budget_24
    ):
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="50AA",
            term="STCG",
            rate_pct=None,  # Slab rate
            holding_days=days,
            ltcg_threshold_days=999999,
            not_verified_note=not_verified_note,
            holding_from=acq_date,
        )

    # Holding period in months: "more than" this many months is long-term.
    # See docs/tax-rules.md#holding-periods
    equity_oriented = scheme_basis == "equity_oriented"
    # A listed asset that is neither a share nor a gold bond is a unit (a gold, debt or overseas
    # ETF), even when it was stored as `equity` and its name doesn't say it is an ETF.
    if equity_oriented or (listed and (kind == "sgb" or post_budget_24)):
        months = 12
    else:
        months = 24 if post_budget_24 and not listed else 36
    anniv = add_months(acq_date, months)
    threshold = (anniv - acq_date).days
    long_term = sell_date > anniv

    # Listed equity, equity ETF, equity-oriented mutual fund
    # See docs/tax-rules.md#section-111a-stcg, docs/tax-rules.md#section-112a-exemption
    if equity_oriented:
        if long_term:
            return TaxRuleDecision(
                rule_version=RULE_VERSION,
                section="112A",
                term="LTCG",
                rate_pct=LTCG_112A_RATE_FROM_BUDGET_2024 if post_budget_24 else LTCG_112A_RATE_BEFORE_BUDGET_2024,
                holding_days=days,
                ltcg_threshold_days=threshold,
                not_verified_note=not_verified_note,
                holding_from=acq_date,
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
        )

    # Everything else: s.112 long-term, or slab-rate short-term
    # See docs/tax-rules.md#section-112-ltcg
    if long_term:
        return TaxRuleDecision(
            rule_version=RULE_VERSION,
            section="112",
            term="LTCG",
            rate_pct=LTCG_112_RATE_FROM_BUDGET_2024 if post_budget_24 else LTCG_112_RATE_BEFORE_BUDGET_2024,
            holding_days=days,
            ltcg_threshold_days=threshold,
            not_verified_note=not_verified_note,
            holding_from=acq_date,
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


def format_inr(amount: Decimal, decimals: int = 0) -> str:
    """Indian digit grouping (₹4,93,98,115.20), with optional decimal places."""
    sign = "−" if amount < 0 else ""
    value = abs(amount)
    if decimals > 0:
        quant = Decimal(1).scaleb(-decimals)
        text = f"{value.quantize(quant):.{decimals}f}"
        whole, frac = text.split(".")
        digits = whole.lstrip("0") or "0"
    else:
        digits = f"{int(value):d}"
        frac = ""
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
    suffix = f".{frac}" if decimals > 0 else ""
    return f"{sign}₹{grouped}{suffix}"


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
