"""Dividend, SGB coupon, and EPF/PPF interest income tracker (FY Apr-Mar)."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

from chavanni.core.account_labels import account_label as format_account_label
from chavanni.core.ledger.engine import fy_bounds, indian_fy, replay_lots
from chavanni.core.ledger.models import ZERO, Instrument, Ledger, LedgerEvent, ReplayResult
from chavanni.core.ledger.quality import (
    EPF_EMPLOYEE_AMOUNT_MISSING,
    EPF_SPLIT_UNKNOWN,
    FOREIGN_INCOME_AMOUNT_NEEDED,
    FOREIGN_INCOME_TAX_UNSUPPORTED,
    FOREIGN_TAX_UNVERIFIED,
    Quality,
    QualityReason,
    build_quality,
    exact_quality,
    fx_missing_reason,
    group_items,
    make_reason,
    residency_reason,
)
from chavanni.core.pans import pan_id_for
from chavanni.core.tax.foreign import (
    NO_FOREIGN_TAX_CREDIT_NOTE,
    ForeignDividend,
    ForeignTaxStatus,
    convert_foreign_dividend,
    detail_decimal,
    foreign_tax_status,
    payment_correction_request,
)
from chavanni.core.tax.gains import _csv_safe
from chavanni.core.tax.rules import (
    DIVIDEND_PERIODS,
    RULE_VERSION,
    dividend_period_basis,
    dividend_period_rule_ids,
    rule_evidence_for,
    rule_sentence,
    rules_for,
    rules_payload,
)

INCOME_EVENT_TYPES = frozenset({"DIVIDEND", "DIVIDEND_REINVEST", "INTEREST"})

# See docs/tax-rules.md#dividends-and-interest (FA20 s.7, verified 2026-12-17).
DIVIDEND_TAXABLE_FROM = date(2020, 4, 1)
# FA16 inserted s.115BBDA with effect from 1 April 2017 (AY 2017-18, FY 2016-17 income).
DIVIDEND_115BBDA_FROM = date(2016, 4, 1)
# s.115BBDA threshold: domestic-company dividends above ₹10 lakh per owner per year.
DIVIDEND_115BBDA_THRESHOLD = Decimal("1000000")

# The five periods are Form ITR-2 Schedule OS item 10; their dates live in rules.py.
DIVIDEND_QUARTER_BASIS = ""

FY_MONTHS_ORDER = [4, 5, 6, 7, 8, 9, 10, 11, 12, 1, 2, 3]
MONTH_LABELS = {
    1: "Jan",
    2: "Feb",
    3: "Mar",
    4: "Apr",
    5: "May",
    6: "Jun",
    7: "Jul",
    8: "Aug",
    9: "Sep",
    10: "Oct",
    11: "Nov",
    12: "Dec",
}


@dataclass(frozen=True, slots=True)
class IncomeRuleNote:
    section: str
    status: str  # verified | not_verified
    note: str
    rule_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class IncomeEventRow:
    event_id: int
    trade_date: date
    event_type: str
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    account_label: str
    owner_pan: str | None
    amount: Decimal | None
    taxable_amount: Decimal | None
    exempt_amount: Decimal | None
    tax_bucket: str
    rule_section: str | None = None
    rule_status: str | None = None
    quality: Quality = field(default_factory=exact_quality)
    rule_ids: tuple[str, ...] = ()
    rule_evidence: str | None = None
    assumptions: tuple[str, ...] = ()
    rule_version: str = RULE_VERSION
    currency: str = "INR"
    native_amount: Decimal | None = None
    foreign_tax_withheld: Decimal | None = None
    dividend_tax_date: str | None = None
    dividend_tax_country: str | None = None
    # Rates and rupee foreign tax of a dividend that is worked out; None when left by hand.
    foreign: ForeignDividend | None = None
    # What to correct when a foreign payment's recorded amount can't be used.
    amount_request: str | None = None


@dataclass(frozen=True, slots=True)
class DividendQuarter:
    """Dividends received in one of the five Form ITR-2 Schedule OS item 10 periods."""

    quarter: str  # P1 .. P5
    label: str
    start_date: date
    end_date: date
    taxable_dividend: Decimal | None
    exempt_dividend: Decimal | None
    total_dividend: Decimal | None


@dataclass(frozen=True, slots=True)
class InstrumentIncomeRow:
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    events_count: int
    total_amount: Decimal | None
    taxable_amount: Decimal | None
    exempt_amount: Decimal | None
    quality: Quality = field(default_factory=exact_quality)
    unknown_interest: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class MonthlyIncomePoint:
    month_key: str  # YYYY-MM
    label: str  # Apr 26
    taxable_dividend: Decimal | None
    exempt_dividend: Decimal | None
    taxable_interest: Decimal | None
    exempt_interest: Decimal | None
    total: Decimal | None
    unknown_interest: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class IncomeReport:
    fy: str
    pan: str | None
    total_income: Decimal | None
    taxable_dividend: Decimal | None
    exempt_dividend: Decimal | None
    taxable_interest: Decimal | None
    exempt_interest: Decimal | None
    not_verified: bool
    dividend_115bbda_taxable: Decimal
    rule_notes: list[IncomeRuleNote]
    monthly_series: list[MonthlyIncomePoint]
    by_instrument: list[InstrumentIncomeRow]
    events: list[IncomeEventRow]
    quality: Quality = field(default_factory=exact_quality)
    unknown_interest: Decimal = ZERO
    # Added for the tax pack and shown on the Tax page too: active income totals by kind, all
    # computed here so the pack only lays them out.
    rule_version: str = RULE_VERSION
    total_dividend: Decimal | None = ZERO
    gross_interest: Decimal | None = ZERO
    epf_taxable_interest: Decimal | None = ZERO
    epf_exempt_interest: Decimal | None = ZERO
    epf_unknown_interest: Decimal = ZERO
    sgb_interest: Decimal = ZERO
    ppf_interest: Decimal = ZERO
    other_interest: Decimal = ZERO
    dividend_quarters: list[DividendQuarter] = field(default_factory=list)
    dividend_quarter_basis: str = DIVIDEND_QUARTER_BASIS
    dividend_period_rule_ids: tuple[str, ...] = ()
    # Set only for one person with foreign holdings or income in the year, never for a family.
    foreign_tax: ForeignTaxStatus | None = None


def _known_or_none(value: Decimal, unknown: Decimal) -> Decimal | None:
    """A taxable or exempt figure, or None when unknown interest is all there is to say.

    A known part is shown and the unknown part is listed next to it; a zero that may hide unknown
    interest is never shown as ₹0.
    """
    known = _q2(value)
    return None if unknown > ZERO and known == ZERO else known


def _dividend_payer(inst: Instrument, ev: LedgerEvent) -> str:
    """Who paid a dividend: indian_company | indian_fund | foreign | unknown.

    Only dividends of Indian companies (s.10(34)) and Indian mutual funds, including ETFs
    (s.10(35)), were exempt before 1 April 2020. That needs an Indian ISIN, or an AMFI code for a
    fund. Currency is no proof: manual entries and CSV rows are always stored in rupees.
    See docs/tax-rules.md#dividends-and-interest
    """
    isin = (inst.isin or "").strip().upper()
    currencies = {(inst.currency or "INR").upper(), (ev.currency or "INR").upper()}
    if currencies != {"INR"} or (isin and not isin.startswith("IN")):
        return "foreign"
    # An INR INF ISIN is an Indian mutual fund or ETF, whatever kind the instrument was stored as (#23).
    if isin.startswith("INF"):
        return "indian_fund"
    if inst.effective_kind == "equity" and isin.startswith(("INE", "IN9")):
        return "indian_company"
    if inst.effective_kind in ("mutual_fund", "etf") and (
        isin.startswith("INF") or (not isin and inst.amfi_code)
    ):
        return "indian_fund"
    return "unknown"


def _q2(v: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _income_assumptions(rule_ids: tuple[str, ...], extra: tuple[str, ...] = ()) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for rule in rules_for(rule_ids):
        for item in rule.assumptions:
            if item not in seen:
                seen.add(item)
                out.append(item)
    for item in extra:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _income_rule_section(section: str, fy: str, fy_start: date) -> str:
    """Show the 2025 Act's schedule/section with the 1961 one in brackets from tax year 2026-27."""
    use_2025 = fy_start.year >= 2026 or fy >= "2026-27"
    if section == "10(11)":
        return "Schedule II Sl. 3 [s.10(11)]" if use_2025 else "10(11)"
    if section == "10(12)":
        return (
            "Schedule II Sl. 4 / Rule 277 [s.10(12) / Rule 9D]"
            if use_2025
            else "10(12) / Rule 9D"
        )
    return section


def compute_income(
    ledger: Ledger,
    fy: str,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    replay: ReplayResult | None = None,
) -> IncomeReport:
    """Aggregate dividends, SGB coupons, and EPF/PPF interest for an Indian FY."""
    from chavanni.core.ledger.models import require_rupee_ledger

    require_rupee_ledger(ledger, "compute_income")
    with localcontext() as ctx:
        # Accepted 15-digit event edits can make values exceed the default 28-digit context.
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        return _compute_income(ledger, fy, pan=pan, bucket=bucket, replay=replay)


def _compute_income(
    ledger: Ledger,
    fy: str,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    replay: ReplayResult | None = None,
) -> IncomeReport:
    fy_start, fy_end = fy_bounds(fy)
    rep = replay if replay is not None else replay_lots(ledger)

    # Pre-allocate the s.115BBDA annual threshold per owner PAN across all of that owner's
    # domestic-company dividends in this FY, before any bucket display filter. The threshold is
    # per owner and per FY, never a household total (issue #64).
    # See docs/tax-rules.md#dividends-and-interest
    company_dividend_events: list[tuple[date, int, Decimal, str | None]] = []
    for ev in ledger.events:
        if ev.event_type not in ("DIVIDEND", "DIVIDEND_REINVEST"):
            continue
        if ev.trade_date < fy_start or ev.trade_date > fy_end:
            continue
        if ev.trade_date >= DIVIDEND_TAXABLE_FROM:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.status == "superseded":
            continue
        if pan and acc.owner_pan != pan:
            continue
        inst = ledger.instruments[ev.instrument_id]
        if getattr(ev, "fx_missing_date", None) is not None:
            continue
        if _dividend_payer(inst, ev) != "indian_company":
            continue
        amt = _q2(ev.amount)
        if amt <= ZERO:
            continue
        company_dividend_events.append((ev.trade_date, ev.id, amt, acc.owner_pan))
    # Accounts with no PAN go last. They may belong to any owner, so they share the allowance of
    # the owner who used most of it. Their own allowance could understate tax.
    company_dividend_events.sort(key=lambda item: (not item[3], item[0], item[1]))
    remaining_115bbda: dict[str, Decimal] = {}
    allocation_115bbda: dict[int, tuple[Decimal, Decimal]] = {}
    threshold_applies = fy_start >= DIVIDEND_115BBDA_FROM
    for _trade_date, event_id, amount, owner_pan in company_dividend_events:
        if not threshold_applies:
            allocation_115bbda[event_id] = (ZERO, amount)
            continue
        owner_key = owner_pan or ""
        if owner_key:
            remaining = remaining_115bbda.get(owner_key, DIVIDEND_115BBDA_THRESHOLD)
        else:
            remaining = min(remaining_115bbda.values(), default=DIVIDEND_115BBDA_THRESHOLD)
        exempt_part = min(amount, remaining)
        taxable_part = amount - exempt_part
        remaining_115bbda[owner_key] = remaining - exempt_part
        allocation_115bbda[event_id] = (taxable_part, exempt_part)

    events_by_id = {ev.id: ev for ev in ledger.events}
    events_out: list[IncomeEventRow] = []
    inst_acc: dict[int, dict[str, object]] = {}
    month_buckets: dict[tuple[int, int], dict[str, object]] = defaultdict(
        lambda: {
            "div": ZERO,
            "ex_div": ZERO,
            "tax_int": ZERO,
            "ex_int": ZERO,
            "int_gross": ZERO,
            "unknown_int": False,
            "unknown_int_amt": ZERO,
            "counted_div": 0,
            "counted_int": 0,
            "left_out_div": False,
            "left_out_int": False,
        }
    )
    daily_dividends: dict[date, list[Decimal]] = defaultdict(lambda: [ZERO, ZERO])
    counted_div_dates: set[date] = set()
    left_out_div_dates: set[date] = set()
    report_reasons: list[QualityReason] = []
    doubtful: list[tuple[bool, object, Decimal | None, list[str]]] = []

    tot_div = ZERO
    tot_ex_div = ZERO
    tot_tax_int = ZERO
    tot_ex_int = ZERO
    tot_gross_int = ZERO
    tot_unknown_int = ZERO
    tot_115bbda = ZERO
    tot_epf_tax = ZERO
    tot_epf_ex = ZERO
    tot_epf_unknown = ZERO
    tot_sgb = ZERO
    tot_ppf = ZERO
    tot_other = ZERO
    counted_div_count = 0
    counted_int_count = 0
    saw_pre_2020_company = False
    saw_pre_2020_mf = False
    saw_115bbda = False
    saw_unknown_payer = False
    saw_epf_interest = False
    saw_epf_post_2021 = False
    saw_epf_missing = False
    saw_epf_unknown_split = False
    saw_left_out_income = False
    saw_left_out_div = False
    saw_left_out_int = False
    saw_foreign_by_hand = False
    saw_foreign_dividend = False

    for ev in ledger.events:
        if ev.event_type not in INCOME_EVENT_TYPES:
            continue
        if ev.trade_date < fy_start or ev.trade_date > fy_end:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.status == "superseded":
            continue
        if pan and acc.owner_pan != pan:
            continue
        inst = ledger.instruments[ev.instrument_id]
        if not inst.matches_bucket(bucket):
            continue
        ev_raw_ccy = str(getattr(ev, "raw_currency", inst.currency) or "INR").strip().upper() or "INR"
        ev_fx_missing = getattr(ev, "fx_missing_date", None)
        is_div_ev = ev.event_type in ("DIVIDEND", "DIVIDEND_REINVEST")
        foreign_dividend: ForeignDividend | None = None
        if ev_raw_ccy != "INR":
            raw_amt = _q2(ev.raw_amount)
            amount_request = payment_correction_request(ev)
            residency = ledger.tax_residency.get((acc.owner_pan or "", fy))
            if ev.event_type == "DIVIDEND" and residency and amount_request is None:
                # See docs/tax-rules.md#foreign-shares-and-dividends
                foreign_dividend = convert_foreign_dividend(ledger, ev)
                ev_fx_missing = foreign_dividend.gross_missing_for
        if ev_raw_ccy != "INR" and (foreign_dividend is None or foreign_dividend.gross is None):
            # Left out of the totals: worked out by hand, or waiting for an exchange rate.
            saw_foreign_by_hand = saw_foreign_by_hand or (
                foreign_dividend is None and amount_request is None
            )
            saw_left_out_income = True
            if is_div_ev:
                saw_left_out_div = True
                month_buckets[(ev.trade_date.year, ev.trade_date.month)]["left_out_div"] = True
                left_out_div_dates.add(ev.trade_date)
            else:
                saw_left_out_int = True
                month_buckets[(ev.trade_date.year, ev.trade_date.month)]["left_out_int"] = True
            raw_detail = ev.raw_detail if isinstance(ev.raw_detail, dict) else {}
            raw_withheld = raw_detail.get("foreign_tax_withheld")
            withheld_dec: Decimal | None = None
            if raw_withheld not in (None, ""):
                try:
                    withheld_dec = _q2(Decimal(str(raw_withheld)))
                except Exception:
                    withheld_dec = None
            tax_date_str = (
                str(raw_detail["dividend_tax_date"])
                if raw_detail.get("dividend_tax_date")
                else None
            )
            tax_country_str = (
                str(raw_detail["dividend_tax_country"])
                if raw_detail.get("dividend_tax_country")
                else None
            )
            needs_rate_only = foreign_dividend is not None
            ev_reasons: list[QualityReason] = []
            if amount_request is not None:
                ev_reasons.append(
                    make_reason(FOREIGN_INCOME_AMOUNT_NEEDED, detail=amount_request)
                )
            elif not needs_rate_only:
                ev_reasons.append(
                    make_reason(
                        FOREIGN_INCOME_TAX_UNSUPPORTED,
                        detail=(
                            f"{ev.event_type.replace('_', ' ').title()} of {ev_raw_ccy} "
                            f"{raw_amt:.2f} on {ev.trade_date.isoformat()} is left out of tax "
                            "totals; work out the tax by hand."
                        ),
                    )
                )
            if ev.event_type == "DIVIDEND" and acc.owner_pan and residency is None:
                ev_reasons.append(
                    residency_reason(
                        fy, pan=acc.owner_pan, pan_id=pan_id_for(ledger, acc.owner_pan)
                    )
                )
            if ev_fx_missing is not None and amount_request is None:
                ev_reasons.append(fx_missing_reason(ev_raw_ccy, ev_fx_missing))
            report_reasons.extend(ev_reasons)
            doubtful.append((True, ev.id, None, [r.code for r in ev_reasons]))
            ev_q = build_quality(
                ev_reasons,
                figure="income",
                figure_known=False,
                cap_unknown=False,
            )
            events_out.append(
                IncomeEventRow(
                    event_id=ev.id,
                    trade_date=ev.trade_date,
                    event_type=ev.event_type,
                    instrument_id=inst.id,
                    instrument_name=inst.name,
                    isin=inst.isin,
                    kind=inst.kind,
                    account_label=format_account_label(
                        acc.institution, acc.external_id, acc.kind
                    ),
                    owner_pan=acc.owner_pan,
                    amount=(
                        None
                        if ev_fx_missing is not None or amount_request is not None
                        else _q2(ev.amount)
                    ),
                    taxable_amount=None,
                    exempt_amount=None,
                    tax_bucket=(
                        "foreign_income_amount_needed"
                        if amount_request is not None
                        else "foreign_dividend_needs_rate"
                        if needs_rate_only
                        else "manual_foreign_income"
                    ),
                    rule_section=(
                        "IFOS"
                        if needs_rate_only or amount_request is not None
                        else "Work out by hand"
                    ),
                    rule_status=(
                        "not_verified"
                        if needs_rate_only or amount_request is not None
                        else "unsupported"
                    ),
                    quality=ev_q,
                    rule_ids=(),
                    rule_evidence=None,
                    assumptions=(),
                    rule_version=RULE_VERSION,
                    currency=ev_raw_ccy,
                    native_amount=raw_amt if raw_amt != ZERO else None,
                    foreign_tax_withheld=withheld_dec,
                    dividend_tax_date=tax_date_str,
                    dividend_tax_country=tax_country_str,
                    foreign=foreign_dividend,
                    amount_request=amount_request,
                )
            )
            entry = inst_acc.setdefault(
                inst.id,
                {
                    "cnt": 0,
                    "counted_cnt": 0,
                    "total": ZERO,
                    "tax": ZERO,
                    "ex": ZERO,
                    "unknown": False,
                    "unknown_amt": ZERO,
                    "left_out": False,
                    "reasons": [],
                },
            )
            entry["cnt"] = int(entry["cnt"]) + 1
            entry["left_out"] = True
            entry["reasons"] = list(entry["reasons"]) + ev_reasons
            continue
        amt = (
            foreign_dividend.gross
            if foreign_dividend is not None and foreign_dividend.gross is not None
            else _q2(ev.amount)
        )
        if amt <= ZERO:
            continue
        rule_section: str | None = None
        rule_status: str | None = None
        rule_ids: tuple[str, ...] = ()
        event_reasons: list[QualityReason] = []

        if ev.event_type in ("DIVIDEND", "DIVIDEND_REINVEST"):
            # See docs/tax-rules.md#dividends-and-interest
            payer = _dividend_payer(inst, ev)
            if foreign_dividend is not None:
                saw_foreign_dividend = True
                tax_amt = amt
                ex_amt = ZERO
                tax_bucket = "taxable_ifos"
                rule_section = "IFOS"
                rule_status = "not_verified"
                rule_ids = (
                    "dividend_foreign_taxable",
                    "foreign_dividend_rate",
                    "foreign_dividend_payment_date",
                )
                event_reasons.append(make_reason(FOREIGN_TAX_UNVERIFIED, value=amt))
                if foreign_dividend.foreign_tax is not None:
                    rule_ids = (*rule_ids, "foreign_tax_rate")
                if foreign_dividend.foreign_tax_missing_for is not None:
                    event_reasons.append(
                        fx_missing_reason(ev_raw_ccy, foreign_dividend.foreign_tax_missing_for)
                    )
                report_reasons.extend(event_reasons)
            elif ev.trade_date >= DIVIDEND_TAXABLE_FROM:
                tax_amt = amt
                ex_amt = ZERO
                tax_bucket = "taxable_ifos"
                rule_section = "IFOS"
                rule_status = "verified"
                rule_ids = (
                    {
                        "foreign": "dividend_foreign_taxable",
                        "unknown": "dividend_payer_unknown_from_2020",
                    }.get(payer, "dividend_taxable_from_2020"),
                )
            elif payer == "indian_company":
                taxable_part, exempt_part = allocation_115bbda.get(ev.id, (ZERO, amt))
                if taxable_part > ZERO:
                    tax_amt = taxable_part
                    ex_amt = exempt_part
                    tax_bucket = "not_verified_115bbda"
                    rule_section = "10(34) / 115BBDA" if ex_amt > ZERO else "115BBDA"
                    rule_status = "not_verified"
                    rule_ids = (
                        ("dividend_exempt_10_34" if ex_amt > ZERO else "dividend_115bbda"),
                        "dividend_115bbda",
                        "dividend_115bbda_applicability",
                    )
                    rule_ids = tuple(dict.fromkeys(rule_ids))
                    saw_pre_2020_company = True
                    saw_115bbda = True
                    tot_115bbda += tax_amt
                else:
                    tax_amt = ZERO
                    ex_amt = amt
                    tax_bucket = "exempt_s10_34"
                    rule_section = "10(34)"
                    rule_status = "verified"
                    rule_ids = ("dividend_exempt_10_34",)
                    saw_pre_2020_company = True
            elif payer == "indian_fund":
                tax_amt = ZERO
                ex_amt = amt
                tax_bucket = "exempt_s10_35"
                rule_section = "10(35)"
                rule_status = "verified"
                rule_ids = ("dividend_exempt_10_35",)
                saw_pre_2020_mf = True
            else:
                # Foreign dividends were never exempt: s.10(34) covers only dividends referred to
                # in s.115-O. A payer that can't be told is taxed too, so tax isn't understated.
                tax_amt = amt
                ex_amt = ZERO
                tax_bucket = "taxable_ifos"
                rule_section = "IFOS"
                rule_status = "not_verified" if payer == "unknown" else "verified"
                rule_ids = (
                    ("dividend_payer_unknown",)
                    if payer == "unknown"
                    else ("dividend_foreign_taxable",)
                )
                saw_unknown_payer = saw_unknown_payer or payer == "unknown"
            tot_div += tax_amt
            tot_ex_div += ex_amt
            counted_div_count += 1
            counted_div_dates.add(ev.trade_date)
            daily_dividends[ev.trade_date][0] += tax_amt
            daily_dividends[ev.trade_date][1] += ex_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["div"] += tax_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["ex_div"] += ex_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["counted_div"] += 1
        elif inst.kind == "ppf":
            # See docs/tax-rules.md#dividends-and-interest
            tax_amt = ZERO
            ex_amt = amt
            tax_bucket = "exempt"
            rule_section = _income_rule_section("10(11)", fy, fy_start)
            rule_status = "supported"
            rule_ids = ("ppf_interest_exempt",)
            tot_ex_int += ex_amt
            tot_gross_int += amt
            tot_ppf += amt
            counted_int_count += 1
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["ex_int"] += ex_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["int_gross"] += amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["counted_int"] += 1
        elif inst.kind == "epf":
            # See docs/tax-rules.md#epf-taxable-interest
            epf_state = rep.cash_balances.get((ev.account_id, ev.instrument_id))
            event_split = (
                epf_state.epf_interest_splits.get(ev.id) if epf_state is not None else None
            )
            epf_pre_2021 = ev.trade_date < date(2021, 4, 1)
            if epf_pre_2021:
                rule_ids = ("epf_interest_pre_2021_exempt",)
            else:
                rule_ids = (
                    "epf_interest_taxable",
                    "epf_withdrawal_order",
                    "epf_pan_limit",
                    "epf_interest_year_split",
                )
            saw_epf_interest = True
            saw_epf_post_2021 = saw_epf_post_2021 or not epf_pre_2021
            interest_fy = indian_fy(ev.trade_date)
            # Estimated only where it matters: a missing contribution split affects its own year
            # and later years, never earlier years (issue #22 fix round).
            missing_ids = sorted(
                mid
                for mid in (epf_state.epf_missing_employee_events if epf_state else ())
                if (missing_ev := events_by_id.get(mid)) is not None
                and indian_fy(missing_ev.trade_date) <= interest_fy
            )
            if missing_ids:
                saw_epf_missing = True
                missing_id = missing_ids[0]
                missing_ev = events_by_id.get(missing_id)
                when = missing_ev.trade_date.isoformat() if missing_ev is not None else f"#{missing_id}"
                missing_inst_id = missing_ev.instrument_id if missing_ev is not None else inst.id
                missing_reason = make_reason(
                    EPF_EMPLOYEE_AMOUNT_MISSING,
                    value=amt,
                    detail=(
                        f"The contribution on {when} has no employee amount; the whole contribution "
                        "counts as the employee's own."
                    ),
                    link_path=f"/holdings?instrument={missing_inst_id}&edit_event={missing_id}",
                    link_label="Edit contribution",
                )
                event_reasons.append(missing_reason)
                report_reasons.append(missing_reason)
            epf_rule_code = "10(11)" if epf_pre_2021 else "10(12)"
            if event_split is None:
                tax_amt = None
                ex_amt = None
                tax_bucket = "unknown"
                rule_section = _income_rule_section(epf_rule_code, fy, fy_start)
                rule_status = "verified" if epf_pre_2021 else "not_verified"
                saw_epf_unknown_split = not epf_pre_2021
                tot_unknown_int += amt
                tot_epf_unknown += amt
                month_buckets[(ev.trade_date.year, ev.trade_date.month)]["unknown_int"] = True
                month_buckets[(ev.trade_date.year, ev.trade_date.month)]["unknown_int_amt"] += amt
                unknown_reason = make_reason(
                    EPF_SPLIT_UNKNOWN,
                    value=amt,
                    link_path=f"/holdings?instrument={inst.id}",
                    link_label="Open EPF holding",
                )
                event_reasons.append(unknown_reason)
                report_reasons.append(unknown_reason)
            else:
                tax_amt = _q2(event_split.taxable)
                ex_amt = amt - tax_amt
                tax_bucket = "epf_split" if tax_amt > ZERO else "exempt"
                rule_section = _income_rule_section(epf_rule_code, fy, fy_start)
                # The docs mark the withdrawal order and the whole-year ₹5 L reading not verified.
                rule_status = "verified" if epf_pre_2021 else "not_verified"
                tot_tax_int += tax_amt
                tot_ex_int += ex_amt
                tot_epf_tax += tax_amt
                tot_epf_ex += ex_amt
                month_buckets[(ev.trade_date.year, ev.trade_date.month)]["tax_int"] += tax_amt
                month_buckets[(ev.trade_date.year, ev.trade_date.month)]["ex_int"] += ex_amt
            tot_gross_int += amt
            counted_int_count += 1
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["int_gross"] += amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["counted_int"] += 1
        else:
            # SGB 2.5% coupon and other taxable interest
            # See docs/tax-rules.md#dividends-and-interest
            tax_amt = amt
            ex_amt = ZERO
            tax_bucket = "taxable_ifos"
            if inst.kind == "sgb":
                rule_ids = ("sgb_interest_taxable",)
                rule_status = "verified"
                tot_sgb += amt
            else:
                rule_ids = ("other_interest_unverified",)
                rule_status = "not_verified"
                tot_other += amt
            tot_tax_int += tax_amt
            tot_gross_int += amt
            counted_int_count += 1
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["tax_int"] += tax_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["int_gross"] += amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["counted_int"] += 1

        event_quality = (
            exact_quality(note="This income entry has all its inputs.")
            if not event_reasons
            else build_quality(event_reasons, cap_unknown=foreign_dividend is not None)
        )
        events_out.append(
            IncomeEventRow(
                event_id=ev.id,
                trade_date=ev.trade_date,
                event_type=ev.event_type,
                instrument_id=inst.id,
                instrument_name=inst.name,
                isin=inst.isin,
                kind=inst.kind,
                account_label=format_account_label(acc.institution, acc.external_id, acc.kind),
                owner_pan=acc.owner_pan,
                amount=amt,
                taxable_amount=tax_amt,
                exempt_amount=ex_amt,
                tax_bucket=tax_bucket,
                rule_section=rule_section,
                rule_status=rule_status,
                quality=event_quality,
                rule_ids=rule_ids,
                rule_evidence=rule_evidence_for(rule_ids),
                assumptions=_income_assumptions(rule_ids),
                rule_version=RULE_VERSION,
                currency=ev_raw_ccy,
                native_amount=_q2(ev.raw_amount) if foreign_dividend is not None else None,
                foreign_tax_withheld=(
                    detail_decimal(ev.raw_detail.get("foreign_tax_withheld"))
                    if foreign_dividend is not None
                    else None
                ),
                dividend_tax_date=(
                    ev.raw_detail.get("dividend_tax_date") if foreign_dividend is not None else None
                ),
                dividend_tax_country=(
                    ev.raw_detail.get("dividend_tax_country")
                    if foreign_dividend is not None
                    else None
                ),
                foreign=foreign_dividend,
            )
        )

        entry = inst_acc.setdefault(
            inst.id,
            {
                "cnt": 0,
                "counted_cnt": 0,
                "total": ZERO,
                "tax": ZERO,
                "ex": ZERO,
                "unknown": False,
                "unknown_amt": ZERO,
                "left_out": False,
                "reasons": [],
            },
        )
        entry["cnt"] = int(entry["cnt"]) + 1
        entry["counted_cnt"] = int(entry["counted_cnt"]) + 1
        entry["total"] = Decimal(entry["total"]) + amt
        if tax_amt is not None and ex_amt is not None:
            entry["tax"] = Decimal(entry["tax"]) + tax_amt
            entry["ex"] = Decimal(entry["ex"]) + ex_amt
        else:
            entry["unknown"] = True
            entry["unknown_amt"] = Decimal(entry["unknown_amt"]) + amt
        if event_reasons:
            doubtful.append((tax_amt is None, ev.id, amt, [r.code for r in event_reasons]))
            entry["reasons"] = list(entry["reasons"]) + event_reasons

    events_out.sort(key=lambda e: (e.trade_date, e.event_id), reverse=True)

    def _partial_or_none(value: Decimal, *, has_counted: bool, has_left_out: bool) -> Decimal | None:
        return None if (has_left_out and not has_counted) else _q2(value)

    by_inst: list[InstrumentIncomeRow] = []
    for iid, d in inst_acc.items():
        inst = ledger.instruments[iid]
        inst_reasons = list(d["reasons"])
        unknown_amt = Decimal(d["unknown_amt"])
        has_left_out = bool(d.get("left_out"))
        counted_cnt = int(d.get("counted_cnt", 0))
        if has_left_out and counted_cnt == 0:
            total_amount: Decimal | None = None
            taxable_amount: Decimal | None = None
            exempt_amount: Decimal | None = None
            some_known = False
        else:
            total_amount = _q2(Decimal(d["total"]))
            taxable_amount = _known_or_none(Decimal(d["tax"]), unknown_amt)
            exempt_amount = _known_or_none(Decimal(d["ex"]), unknown_amt)
            some_known = taxable_amount is not None or exempt_amount is not None
        inst_q = (
            exact_quality(note="All inputs are known.")
            if not inst_reasons
            else build_quality(
                inst_reasons,
                figure="income",
                figure_known=some_known,
                cap_unknown=some_known,
            )
        )
        by_inst.append(
            InstrumentIncomeRow(
                instrument_id=iid,
                instrument_name=inst.name,
                isin=inst.isin,
                kind=inst.kind,
                events_count=int(d["cnt"]),
                total_amount=total_amount,
                taxable_amount=taxable_amount,
                exempt_amount=exempt_amount,
                quality=inst_q,
                unknown_interest=_q2(unknown_amt),
            )
        )
    by_inst.sort(key=lambda r: (r.total_amount is not None, r.total_amount or ZERO), reverse=True)

    # 12-month Apr-Mar series (partial INR sums when mixed; None when only left-out rows exist).
    start_yr = fy_start.year
    monthly: list[MonthlyIncomePoint] = []
    for m in FY_MONTHS_ORDER:
        yr = start_yr if m >= 4 else start_yr + 1
        b = month_buckets[(yr, m)]
        m_counted_div = int(b["counted_div"]) > 0
        m_counted_int = int(b["counted_int"]) > 0
        m_left_div = bool(b["left_out_div"])
        m_left_int = bool(b["left_out_int"])
        d_val = _partial_or_none(
            Decimal(b["div"]), has_counted=m_counted_div, has_left_out=m_left_div
        )
        ed_val = _partial_or_none(
            Decimal(b["ex_div"]), has_counted=m_counted_div, has_left_out=m_left_div
        )
        unknown_int = Decimal(b["unknown_int_amt"])
        ti_val = (
            None
            if (m_left_int and not m_counted_int)
            else _known_or_none(Decimal(b["tax_int"]), unknown_int)
        )
        ei_val = (
            None
            if (m_left_int and not m_counted_int)
            else _known_or_none(Decimal(b["ex_int"]), unknown_int)
        )
        gross_int = _q2(Decimal(b["int_gross"]))
        m_total = _partial_or_none(
            Decimal(b["div"]) + Decimal(b["ex_div"]) + gross_int,
            has_counted=(m_counted_div or m_counted_int),
            has_left_out=(m_left_div or m_left_int),
        )
        monthly.append(
            MonthlyIncomePoint(
                month_key=f"{yr}-{m:02d}",
                label=f"{MONTH_LABELS[m]} {yr % 100:02d}",
                taxable_dividend=d_val,
                exempt_dividend=ed_val,
                taxable_interest=ti_val,
                exempt_interest=ei_val,
                total=m_total,
                unknown_interest=_q2(unknown_int),
            )
        )

    dividend_quarters: list[DividendQuarter] = []
    for spec in DIVIDEND_PERIODS:
        q_start = date(
            start_yr + spec.start_year_offset, spec.start_month, spec.start_day
        )
        q_end = date(start_yr + spec.end_year_offset, spec.end_month, spec.end_day)
        q_has_counted = any(q_start <= day <= q_end for day in counted_div_dates)
        q_has_left_out = any(q_start <= day <= q_end for day in left_out_div_dates)
        if q_has_left_out and not q_has_counted:
            q_tax: Decimal | None = None
            q_ex: Decimal | None = None
            q_tot: Decimal | None = None
        else:
            q_tax = _q2(
                sum(
                    (
                        pair[0]
                        for day, pair in daily_dividends.items()
                        if q_start <= day <= q_end
                    ),
                    ZERO,
                )
            )
            q_ex = _q2(
                sum(
                    (
                        pair[1]
                        for day, pair in daily_dividends.items()
                        if q_start <= day <= q_end
                    ),
                    ZERO,
                )
            )
            q_tot = _q2(q_tax + q_ex)
        if q_start.year == q_end.year:
            label = f"{spec.label} {q_start.year}"
        else:
            prefix, _, suffix = spec.label.partition(" to ")
            label = f"{prefix} {q_start.year} to {suffix} {q_end.year}"
        dividend_quarters.append(
            DividendQuarter(
                quarter=spec.key,
                label=label,
                start_date=q_start,
                end_date=q_end,
                taxable_dividend=q_tax,
                exempt_dividend=q_ex,
                total_dividend=q_tot,
            )
        )

    rule_notes: list[IncomeRuleNote] = []
    if saw_pre_2020_company:
        company_note = rule_sentence("dividend_exempt_10_34")
        if threshold_applies:
            company_note += " " + rule_sentence("dividend_115bbda")
        company_note += " See docs/tax-rules.md#dividends-and-interest."
        rule_notes.append(
            IncomeRuleNote(
                section="10(34)",
                status="verified",
                note=company_note,
                rule_ids=("dividend_exempt_10_34",)
                + (("dividend_115bbda",) if threshold_applies else ()),
            )
        )
    if saw_pre_2020_mf:
        rule_notes.append(
            IncomeRuleNote(
                section="10(35)",
                status="verified",
                note=rule_sentence("dividend_exempt_10_35")
                + " See docs/tax-rules.md#dividends-and-interest.",
                rule_ids=("dividend_exempt_10_35",),
            )
        )
    if saw_unknown_payer:
        rule_notes.append(
            IncomeRuleNote(
                section="IFOS",
                status="not_verified",
                note=(
                    rule_sentence("dividend_payer_unknown")
                    + " Some dividends received before 1 April 2020 are treated as taxable because "
                    "the app cannot tell whether an Indian company or fund paid them. If one did, "
                    "they may be exempt. See docs/tax-rules.md#dividends-and-interest."
                ),
                rule_ids=("dividend_payer_unknown",),
            )
        )
    if saw_115bbda:
        rule_notes.append(
            IncomeRuleNote(
                section="115BBDA",
                status="not_verified",
                note=(
                    rule_sentence("dividend_115bbda")
                    + " "
                    + rule_sentence("dividend_115bbda_applicability")
                    + " Accounts with no PAN share the allowance of the person who used most of it. "
                    "See docs/tax-rules.md#dividends-and-interest."
                ),
                rule_ids=("dividend_115bbda", "dividend_115bbda_applicability"),
            )
        )
    if saw_epf_post_2021:
        withdrawal_rule = rule_sentence("epf_withdrawal_order")
        withdrawal_rule = withdrawal_rule[:1].lower() + withdrawal_rule[1:]
        pan_rule = rule_sentence("epf_pan_limit")
        pan_rule = pan_rule[:1].lower() + pan_rule[1:]
        epf_note = (
            rule_sentence("epf_interest_taxable")
            + " The law does not say which account a withdrawal reduces, so "
            + withdrawal_rule
            + " "
            + pan_rule
            + " The ₹5,00,000 limit without employer contributions applies to a whole fund year "
            "only when every contribution of that year has both amounts recorded and the employer "
            "part is 0; otherwise the ₹2,50,000 limit applies, including to interest credited "
            "earlier in that year."
        )
        if saw_epf_missing:
            epf_note += (
                " A contribution with no employee amount counts wholly as the employee's own "
                "(which does not understate tax) and its interest split is estimated."
            )
        if saw_epf_unknown_split:
            epf_note += (
                " An EPF interest credit whose balance/composition is not known (no balance on "
                "record, an opening balance without its taxable part, or a credit after a full "
                "withdrawal) is listed with an unknown split and left out of the taxable and "
                "exempt interest totals."
            )
        epf_note += " See docs/tax-rules.md#epf-taxable-interest."
        rule_notes.append(
            IncomeRuleNote(
                section=_income_rule_section("10(12)", fy, fy_start),
                status="not_verified",
                note=epf_note,
                rule_ids=(
                    "epf_interest_taxable",
                    "epf_withdrawal_order",
                    "epf_pan_limit",
                    "epf_interest_year_split",
                ),
            )
        )
    elif saw_epf_interest:
        rule_notes.append(
            IncomeRuleNote(
                section=_income_rule_section("10(11)", fy, fy_start),
                status="verified",
                note=rule_sentence("epf_interest_pre_2021_exempt")
                + " See docs/tax-rules.md#epf-taxable-interest.",
                rule_ids=("epf_interest_pre_2021_exempt",),
            )
        )

    if saw_foreign_dividend:
        foreign_ids = (
            "dividend_foreign_taxable",
            "foreign_dividend_rate",
            "foreign_dividend_payment_date",
            "foreign_tax_rate",
        )
        rule_notes.append(
            IncomeRuleNote(
                section="IFOS",
                status="not_verified",
                note=" ".join(rule_sentence(rule_id) for rule_id in foreign_ids)
                + f" {NO_FOREIGN_TAX_CREDIT_NOTE}"
                " See docs/tax-rules.md#foreign-shares-and-dividends.",
                rule_ids=foreign_ids,
            )
        )
    if saw_foreign_by_hand:
        rule_notes.append(
            IncomeRuleNote(
                section="Work out by hand",
                status="not_verified",
                note=(
                    ("Some dividends" if saw_foreign_dividend else "Dividends")
                    + " and interest recorded in a foreign currency are left out of "
                    "Indian tax totals; work out their tax and any Foreign Tax Credit by hand. "
                    "Foreign dividends already recorded in rupees count as before."
                ),
                rule_ids=(),
            )
        )

    has_any_counted = (counted_div_count + counted_int_count) > 0
    report_quality = (
        exact_quality(note="No dividend or interest payouts in this FY.")
        if not events_out and not report_reasons
        else replace(
            build_quality(
                report_reasons,
                figure="income",
                figure_known=has_any_counted or not saw_left_out_income,
                cap_unknown=has_any_counted,
            ),
            groups=group_items(doubtful),
        )
    )
    return IncomeReport(
        fy=fy,
        pan=pan,
        total_income=_partial_or_none(
            tot_div + tot_ex_div + tot_gross_int,
            has_counted=has_any_counted,
            has_left_out=saw_left_out_income,
        ),
        taxable_dividend=_partial_or_none(
            tot_div,
            has_counted=counted_div_count > 0,
            has_left_out=saw_left_out_div,
        ),
        exempt_dividend=_partial_or_none(
            tot_ex_div,
            has_counted=counted_div_count > 0,
            has_left_out=saw_left_out_div,
        ),
        taxable_interest=(
            None
            if (saw_left_out_int and counted_int_count == 0)
            else _known_or_none(tot_tax_int, tot_unknown_int)
        ),
        exempt_interest=(
            None
            if (saw_left_out_int and counted_int_count == 0)
            else _known_or_none(tot_ex_int, tot_unknown_int)
        ),
        not_verified=(
            saw_115bbda
            or saw_unknown_payer
            or saw_epf_post_2021
            or saw_epf_unknown_split
            or saw_foreign_dividend
        ),
        dividend_115bbda_taxable=_q2(tot_115bbda),
        rule_notes=rule_notes,
        monthly_series=monthly,
        by_instrument=by_inst,
        events=events_out,
        quality=report_quality,
        unknown_interest=_q2(tot_unknown_int),
        rule_version=RULE_VERSION,
        total_dividend=_partial_or_none(
            tot_div + tot_ex_div,
            has_counted=counted_div_count > 0,
            has_left_out=saw_left_out_div,
        ),
        gross_interest=_partial_or_none(
            tot_gross_int,
            has_counted=counted_int_count > 0,
            has_left_out=saw_left_out_int,
        ),
        epf_taxable_interest=_known_or_none(tot_epf_tax, tot_epf_unknown),
        epf_exempt_interest=_known_or_none(tot_epf_ex, tot_epf_unknown),
        epf_unknown_interest=_q2(tot_epf_unknown),
        sgb_interest=_q2(tot_sgb),
        ppf_interest=_q2(tot_ppf),
        other_interest=_q2(tot_other),
        dividend_quarters=dividend_quarters,
        dividend_quarter_basis=dividend_period_basis(fy),
        dividend_period_rule_ids=dividend_period_rule_ids(fy),
        foreign_tax=foreign_tax_status(ledger, fy, pan, rep) if pan else None,
    )


def export_income_csv(report: IncomeReport) -> str:
    """Export FY dividend and interest income ledger as CSV for ITR IFOS reconciliation."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "FY",
            "Date",
            "PAN",
            "Account",
            "Instrument",
            "ISIN",
            "Kind",
            "Event Type",
            "Gross Amount (INR)",
            "Taxable Amount (INR)",
            "Exempt Amount (INR)",
            "Tax Classification",
            "Rule Section",
            "Rule Status",
            "Rule IDs",
            "Rule Evidence",
            "Rule Explanation",
            "Assumptions",
            "Status",
        ]
    )

    def _status(e: IncomeEventRow) -> str:
        parts: list[str] = []
        if e.quality.state != "exact":
            parts.append(e.quality.state)
        if e.rule_status == "not_verified":
            parts.append("not verified")
        if not parts:
            parts.append("exact")
        return "; ".join(dict.fromkeys(parts))
    for e in report.events:
        writer.writerow(
            [
                report.fy,
                e.trade_date.isoformat(),
                _csv_safe(e.owner_pan or ""),
                _csv_safe(e.account_label),
                _csv_safe(e.instrument_name),
                _csv_safe(e.isin or ""),
                _csv_safe(e.kind),
                _csv_safe(e.event_type),
                "unknown" if e.amount is None else f"{e.amount:.2f}",
                "unknown" if e.taxable_amount is None else f"{e.taxable_amount:.2f}",
                "unknown" if e.exempt_amount is None else f"{e.exempt_amount:.2f}",
                _csv_safe(e.tax_bucket),
                _csv_safe(e.rule_section or ""),
                _csv_safe(e.rule_status or ""),
                _csv_safe("; ".join(e.rule_ids)),
                _csv_safe(e.rule_evidence or ""),
                _csv_safe(" ".join(item["sentence"] for item in rules_payload(e.rule_ids, report.fy))),
                _csv_safe(" | ".join(e.assumptions)),
                _status(e),
            ]
        )
    return buf.getvalue()
