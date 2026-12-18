"""Dividend, SGB coupon, and EPF/PPF interest income tracker (FY Apr-Mar)."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from chavanni.core.ledger.engine import fy_bounds, replay_lots
from chavanni.core.ledger.models import ZERO, Instrument, Ledger, LedgerEvent
from chavanni.core.tax.gains import _csv_safe

INCOME_EVENT_TYPES = frozenset({"DIVIDEND", "DIVIDEND_REINVEST", "INTEREST"})

# See docs/tax-rules.md#dividends-and-interest (FA20 s.7, verified 2026-12-17).
DIVIDEND_TAXABLE_FROM = date(2020, 4, 1)
# FA16 inserted s.115BBDA with effect from 1 April 2017 (AY 2017-18, FY 2016-17 income).
DIVIDEND_115BBDA_FROM = date(2016, 4, 1)
# s.115BBDA threshold: domestic-company dividends above ₹10 lakh per owner per year.
DIVIDEND_115BBDA_THRESHOLD = Decimal("1000000")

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
    amount: Decimal
    taxable_amount: Decimal
    exempt_amount: Decimal
    tax_bucket: str
    rule_section: str | None = None
    rule_status: str | None = None


@dataclass(frozen=True, slots=True)
class InstrumentIncomeRow:
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    events_count: int
    total_amount: Decimal
    taxable_amount: Decimal
    exempt_amount: Decimal


@dataclass(frozen=True, slots=True)
class MonthlyIncomePoint:
    month_key: str  # YYYY-MM
    label: str  # Apr 26
    taxable_dividend: Decimal
    exempt_dividend: Decimal
    taxable_interest: Decimal
    exempt_interest: Decimal
    total: Decimal


@dataclass(frozen=True, slots=True)
class IncomeReport:
    fy: str
    pan: str | None
    total_income: Decimal
    taxable_dividend: Decimal
    exempt_dividend: Decimal
    taxable_interest: Decimal
    exempt_interest: Decimal
    not_verified: bool
    dividend_115bbda_taxable: Decimal
    rule_notes: list[IncomeRuleNote]
    monthly_series: list[MonthlyIncomePoint]
    by_instrument: list[InstrumentIncomeRow]
    events: list[IncomeEventRow]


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
        return v.quantize(Decimal("0.01"))


def compute_income(
    ledger: Ledger,
    fy: str,
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> IncomeReport:
    """Aggregate dividends, SGB coupons, and EPF/PPF interest for an Indian FY."""
    with localcontext() as ctx:
        # Accepted 15-digit event edits can make values exceed the default 28-digit context.
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        return _compute_income(ledger, fy, pan=pan, bucket=bucket)


def _compute_income(
    ledger: Ledger,
    fy: str,
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> IncomeReport:
    fy_start, fy_end = fy_bounds(fy)
    rep = replay_lots(ledger)

    # Pre-index EPF taxable interest ratio per (account_id, instrument_id)
    epf_taxable_ratio: dict[tuple[int, int], Decimal] = {}
    for key, state in rep.cash_balances.items():
        tot_int = state.exempt_interest + state.taxable_interest
        if tot_int > ZERO:
            epf_taxable_ratio[key] = state.taxable_interest / tot_int
        else:
            epf_taxable_ratio[key] = ZERO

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

    events_out: list[IncomeEventRow] = []
    inst_acc: dict[int, dict[str, Decimal | int]] = {}
    month_buckets: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(
        lambda: {"div": ZERO, "ex_div": ZERO, "tax_int": ZERO, "ex_int": ZERO}
    )

    tot_div = ZERO
    tot_ex_div = ZERO
    tot_tax_int = ZERO
    tot_ex_int = ZERO
    tot_115bbda = ZERO
    saw_pre_2020_company = False
    saw_pre_2020_mf = False
    saw_115bbda = False
    saw_unknown_payer = False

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
        amt = _q2(ev.amount)
        if amt <= ZERO:
            continue
        rule_section: str | None = None
        rule_status: str | None = None

        if ev.event_type in ("DIVIDEND", "DIVIDEND_REINVEST"):
            # See docs/tax-rules.md#dividends-and-interest
            if ev.trade_date >= DIVIDEND_TAXABLE_FROM:
                tax_amt = amt
                ex_amt = ZERO
                tax_bucket = "taxable_ifos"
                rule_section = "IFOS"
                rule_status = "verified"
            elif (payer := _dividend_payer(inst, ev)) == "indian_company":
                taxable_part, exempt_part = allocation_115bbda.get(ev.id, (ZERO, amt))
                if taxable_part > ZERO:
                    tax_amt = taxable_part
                    ex_amt = exempt_part
                    tax_bucket = "not_verified_115bbda"
                    rule_section = "10(34) / 115BBDA" if ex_amt > ZERO else "115BBDA"
                    rule_status = "not_verified"
                    saw_pre_2020_company = True
                    saw_115bbda = True
                    tot_115bbda += tax_amt
                else:
                    tax_amt = ZERO
                    ex_amt = amt
                    tax_bucket = "exempt_s10_34"
                    rule_section = "10(34)"
                    rule_status = "verified"
                    saw_pre_2020_company = True
            elif payer == "indian_fund":
                tax_amt = ZERO
                ex_amt = amt
                tax_bucket = "exempt_s10_35"
                rule_section = "10(35)"
                rule_status = "verified"
                saw_pre_2020_mf = True
            else:
                # Foreign dividends were never exempt: s.10(34) covers only dividends referred to
                # in s.115-O. A payer that can't be told is taxed too, so tax isn't understated.
                tax_amt = amt
                ex_amt = ZERO
                tax_bucket = "taxable_ifos"
                rule_section = "IFOS"
                rule_status = "not_verified" if payer == "unknown" else "verified"
                saw_unknown_payer = saw_unknown_payer or payer == "unknown"
            tot_div += tax_amt
            tot_ex_div += ex_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["div"] += tax_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["ex_div"] += ex_amt
        elif inst.kind == "ppf":
            # See docs/tax-rules.md#dividends-and-interest
            tax_amt = ZERO
            ex_amt = amt
            tax_bucket = "exempt"
            tot_ex_int += ex_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["ex_int"] += ex_amt
        elif inst.kind == "epf":
            # See docs/tax-rules.md#epf-taxable-interest
            epf_state = rep.cash_balances.get((ev.account_id, ev.instrument_id))
            fy_split = epf_state.fy_interest.get(fy) if epf_state is not None else None
            if fy_split is not None and fy_split.total > ZERO:
                ratio = fy_split.taxable / fy_split.total
            else:
                ratio = epf_taxable_ratio.get((ev.account_id, ev.instrument_id), ZERO)
            tax_amt = _q2(amt * ratio)
            ex_amt = amt - tax_amt
            tax_bucket = "epf_split" if tax_amt > ZERO else "exempt"
            tot_tax_int += tax_amt
            tot_ex_int += ex_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["tax_int"] += tax_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["ex_int"] += ex_amt
        else:
            # SGB 2.5% coupon and other taxable interest
            # See docs/tax-rules.md#dividends-and-interest
            tax_amt = amt
            ex_amt = ZERO
            tax_bucket = "taxable_ifos"
            tot_tax_int += tax_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["tax_int"] += tax_amt

        events_out.append(
            IncomeEventRow(
                event_id=ev.id,
                trade_date=ev.trade_date,
                event_type=ev.event_type,
                instrument_id=inst.id,
                instrument_name=inst.name,
                isin=inst.isin,
                kind=inst.kind,
                account_label=f"{acc.institution} · {acc.external_id}",
                owner_pan=acc.owner_pan,
                amount=amt,
                taxable_amount=tax_amt,
                exempt_amount=ex_amt,
                tax_bucket=tax_bucket,
                rule_section=rule_section,
                rule_status=rule_status,
            )
        )

        entry = inst_acc.setdefault(
            inst.id,
            {"cnt": 0, "total": ZERO, "tax": ZERO, "ex": ZERO},
        )
        entry["cnt"] = int(entry["cnt"]) + 1
        entry["total"] = Decimal(entry["total"]) + amt
        entry["tax"] = Decimal(entry["tax"]) + tax_amt
        entry["ex"] = Decimal(entry["ex"]) + ex_amt

    events_out.sort(key=lambda e: (e.trade_date, e.event_id), reverse=True)

    by_inst: list[InstrumentIncomeRow] = []
    for iid, d in inst_acc.items():
        inst = ledger.instruments[iid]
        by_inst.append(
            InstrumentIncomeRow(
                instrument_id=iid,
                instrument_name=inst.name,
                isin=inst.isin,
                kind=inst.kind,
                events_count=int(d["cnt"]),
                total_amount=_q2(Decimal(d["total"])),
                taxable_amount=_q2(Decimal(d["tax"])),
                exempt_amount=_q2(Decimal(d["ex"])),
            )
        )
    by_inst.sort(key=lambda r: r.total_amount, reverse=True)

    # 12-month Apr-Mar series
    start_yr = fy_start.year
    monthly: list[MonthlyIncomePoint] = []
    for m in FY_MONTHS_ORDER:
        yr = start_yr if m >= 4 else start_yr + 1
        b = month_buckets[(yr, m)]
        d_val = _q2(b["div"])
        ed_val = _q2(b["ex_div"])
        ti_val = _q2(b["tax_int"])
        ei_val = _q2(b["ex_int"])
        monthly.append(
            MonthlyIncomePoint(
                month_key=f"{yr}-{m:02d}",
                label=f"{MONTH_LABELS[m]} {yr % 100:02d}",
                taxable_dividend=d_val,
                exempt_dividend=ed_val,
                taxable_interest=ti_val,
                exempt_interest=ei_val,
                total=_q2(d_val + ed_val + ti_val + ei_val),
            )
        )

    rule_notes: list[IncomeRuleNote] = []
    if saw_pre_2020_company:
        company_note = (
            "Company dividends received before 1 April 2020 are exempt under s.10(34) of the "
            "Income-tax Act, 1961."
        )
        if threshold_applies:
            company_note += (
                " The excess above ₹10,00,000 for one PAN in a financial year is taxable under "
                "s.115BBDA."
            )
        company_note += " See docs/tax-rules.md#dividends-and-interest."
        rule_notes.append(IncomeRuleNote(section="10(34)", status="verified", note=company_note))
    if saw_pre_2020_mf:
        rule_notes.append(
            IncomeRuleNote(
                section="10(35)",
                status="verified",
                note=(
                    "Mutual fund IDCW received before 1 April 2020 is exempt under s.10(35) of "
                    "the Income-tax Act, 1961. See docs/tax-rules.md#dividends-and-interest."
                ),
            )
        )
    if saw_unknown_payer:
        rule_notes.append(
            IncomeRuleNote(
                section="IFOS",
                status="not_verified",
                note=(
                    "Some dividends received before 1 April 2020 are treated as taxable because "
                    "the instrument has no Indian ISIN, so the app can't tell whether an Indian "
                    "company or fund paid them. If one did, they may be exempt."
                ),
            )
        )
    if saw_115bbda:
        rule_notes.append(
            IncomeRuleNote(
                section="115BBDA",
                status="not_verified",
                note=(
                    "Company dividends above ₹10,00,000 for one PAN in a financial year: the "
                    "excess is treated as taxable at 10% under s.115BBDA. Accounts with no PAN "
                    "share the allowance of the person who used most of it. Not verified: later "
                    "amendments to whom s.115BBDA applies were not checked. See "
                    "docs/tax-rules.md#dividends-and-interest."
                ),
            )
        )

    return IncomeReport(
        fy=fy,
        pan=pan,
        total_income=_q2(tot_div + tot_ex_div + tot_tax_int + tot_ex_int),
        taxable_dividend=_q2(tot_div),
        exempt_dividend=_q2(tot_ex_div),
        taxable_interest=_q2(tot_tax_int),
        exempt_interest=_q2(tot_ex_int),
        not_verified=saw_115bbda or saw_unknown_payer,
        dividend_115bbda_taxable=_q2(tot_115bbda),
        rule_notes=rule_notes,
        monthly_series=monthly,
        by_instrument=by_inst,
        events=events_out,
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
        ]
    )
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
                f"{e.amount:.2f}",
                f"{e.taxable_amount:.2f}",
                f"{e.exempt_amount:.2f}",
                _csv_safe(e.tax_bucket),
            ]
        )
    return buf.getvalue()
