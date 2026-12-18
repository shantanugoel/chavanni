"""Dividend, SGB coupon, and EPF/PPF interest income tracker (FY Apr-Mar)."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from chavanni.core.ledger.engine import fy_bounds, replay_lots
from chavanni.core.ledger.models import ZERO, Ledger
from chavanni.core.tax.gains import _csv_safe

INCOME_EVENT_TYPES = frozenset({"DIVIDEND", "DIVIDEND_REINVEST", "INTEREST"})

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
    tax_bucket: str  # taxable_ifos | exempt | epf_split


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
    taxable_interest: Decimal
    exempt_interest: Decimal
    total: Decimal


@dataclass(frozen=True, slots=True)
class IncomeReport:
    fy: str
    pan: str | None
    total_income: Decimal
    taxable_dividend: Decimal
    taxable_interest: Decimal
    exempt_interest: Decimal
    monthly_series: list[MonthlyIncomePoint]
    by_instrument: list[InstrumentIncomeRow]
    events: list[IncomeEventRow]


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

    events_out: list[IncomeEventRow] = []
    inst_acc: dict[int, dict[str, Decimal | int]] = {}
    month_buckets: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(
        lambda: {"div": ZERO, "tax_int": ZERO, "ex_int": ZERO}
    )

    tot_div = ZERO
    tot_tax_int = ZERO
    tot_ex_int = ZERO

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
        if ev.amount <= ZERO:
            continue
        amt = _q2(ev.amount)

        if ev.event_type in ("DIVIDEND", "DIVIDEND_REINVEST"):
            # See docs/tax-rules.md#dividends-and-interest
            tax_amt = amt
            ex_amt = ZERO
            tax_bucket = "taxable_ifos"
            tot_div += tax_amt
            month_buckets[(ev.trade_date.year, ev.trade_date.month)]["div"] += tax_amt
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
        ti_val = _q2(b["tax_int"])
        ei_val = _q2(b["ex_int"])
        monthly.append(
            MonthlyIncomePoint(
                month_key=f"{yr}-{m:02d}",
                label=f"{MONTH_LABELS[m]} {yr % 100:02d}",
                taxable_dividend=d_val,
                taxable_interest=ti_val,
                exempt_interest=ei_val,
                total=_q2(d_val + ti_val + ei_val),
            )
        )

    return IncomeReport(
        fy=fy,
        pan=pan,
        total_income=_q2(tot_div + tot_tax_int + tot_ex_int),
        taxable_dividend=_q2(tot_div),
        taxable_interest=_q2(tot_tax_int),
        exempt_interest=_q2(tot_ex_int),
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
