"""Pure-Python XIRR solver and chain-linked Time-Weighted Return (TWR) engine."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, DecimalException, localcontext

from chavanni.core.ledger.engine import (
    CASH_LEDGER_KINDS,
    acquisition_date,
    event_facts,
    latest_price,
    replay_checkpoints,
)
from chavanni.core.ledger.models import HUNDRED, ZERO, HoldingSummary, Ledger, LedgerEvent

INFLOW_TYPES = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "SWITCH_IN",
        "SGB_ISSUE",
        "CONTRIBUTION",
        "TRANSFER_IN",
        "RSU_VEST",
    }
)
OUTFLOW_TYPES = frozenset({"SELL", "SWITCH_OUT", "REDEMPTION", "WITHDRAWAL", "DIVIDEND", "TRANSFER_OUT"})


@dataclass(frozen=True, slots=True)
class XirrResult:
    rate_pct: Decimal | None
    annualised: bool
    multi_root_warning: bool = False


@dataclass(frozen=True, slots=True)
class TwrPoint:
    as_of: date
    portfolio_value: Decimal
    invested: Decimal
    twr_pct: Decimal
    benchmark_pct: Decimal | None


@dataclass(frozen=True, slots=True)
class TwrSeries:
    twr_pct: Decimal | None
    annualised: bool
    benchmark_twr_pct: Decimal | None
    points: list[TwrPoint]


def _xnpv(rate: float, cashflows: list[tuple[float, float]]) -> float:
    return sum(amt / ((1.0 + rate) ** t) for t, amt in cashflows)


def xirr(cashflows: list[tuple[date, Decimal]]) -> XirrResult:
    """Compute money-weighted XIRR in pure Python.

    Refuses to annualise when span < 365 days (returns simple return with annualised=False)
    and flags potential multi-root cashflow streams.
    """
    by_date: dict[date, Decimal] = defaultdict(Decimal)
    for d, amt in cashflows:
        by_date[d] += amt
    filtered = [(d, amt) for d, amt in sorted(by_date.items()) if amt != ZERO]
    if len(filtered) < 2:
        return XirrResult(rate_pct=None, annualised=False)

    start_d = filtered[0][0]
    end_d = filtered[-1][0]
    span_days = (end_d - start_d).days
    if span_days <= 0:
        return XirrResult(rate_pct=None, annualised=False)

    has_pos = any(amt > ZERO for _, amt in filtered)
    has_neg = any(amt < ZERO for _, amt in filtered)
    if not (has_pos and has_neg):
        return XirrResult(rate_pct=None, annualised=False)

    # Check sign changes for multi-root warning
    signs = [1 if amt > ZERO else -1 for _, amt in filtered]
    sign_changes = sum(1 for i in range(1, len(signs)) if signs[i] != signs[i - 1])

    if span_days < 365:
        invested = sum((-amt for _, amt in filtered if amt < ZERO), ZERO)
        returned = sum((amt for _, amt in filtered if amt > ZERO), ZERO)
        if invested <= ZERO:
            return XirrResult(rate_pct=None, annualised=False)
        try:
            # Accepted edits can make a tiny cost against a huge value. Compute the simple return
            # in a wide context and report unknown if it still overflows or is non-finite.
            with localcontext() as ctx:
                ctx.prec = 120
                ctx.Emax = 999_999_999
                ctx.Emin = -999_999_999
                simple_pct = ((returned - invested) / invested * HUNDRED).quantize(Decimal("0.1"))
                if not simple_pct.is_finite():
                    raise ValueError("non-finite XIRR")
        except (DecimalException, OverflowError, ValueError):
            return XirrResult(
                rate_pct=None,
                annualised=False,
                multi_root_warning=sign_changes > 1,
            )
        return XirrResult(
            rate_pct=simple_pct,
            annualised=False,
            multi_root_warning=sign_changes > 1,
        )

    pts = [((d - start_d).days / 365.0, float(amt)) for d, amt in filtered]

    # Scan brackets in (-0.999, 100.0) to detect roots reliably
    grid = [-0.999, -0.95, -0.75, -0.5, -0.25, -0.1, 0.0, 0.08, 0.15, 0.3, 0.6, 1.0, 2.0, 5.0, 10.0, 25.0, 100.0]
    roots: list[float] = []
    vals = []
    for g in grid:
        try:
            v = _xnpv(g, pts)
            vals.append((g, v if math.isfinite(v) else float("nan")))
        except Exception:
            vals.append((g, float("nan")))

    for i in range(len(vals) - 1):
        a, fa = vals[i]
        b, fb = vals[i + 1]
        if fa != fa or fb != fb:
            continue
        if fa == 0.0:
            roots.append(a)
            continue
        if fa * fb < 0:
            lo, hi, flo = a, b, fa
            for _ in range(80):
                mid = (lo + hi) / 2.0
                try:
                    fmid = _xnpv(mid, pts)
                except (OverflowError, ZeroDivisionError, ValueError):
                    break
                if not math.isfinite(fmid):
                    break
                if abs(fmid) < 1e-9 or (hi - lo) < 1e-8:
                    roots.append(mid)
                    break
                if flo * fmid < 0:
                    hi = mid
                else:
                    lo, flo = mid, fmid
            else:
                roots.append((lo + hi) / 2.0)

    if vals and vals[-1][1] == 0.0:
        roots.append(vals[-1][0])

    if not roots:
        return XirrResult(rate_pct=None, annualised=True, multi_root_warning=sign_changes > 1)

    # Prefer the root closest to 12%
    best = min(roots, key=lambda r: abs(r - 0.12))
    pct = Decimal(str(round(best * 100.0, 1)))
    return XirrResult(
        rate_pct=pct,
        annualised=True,
        multi_root_warning=(len(roots) > 1 or sign_changes > 1),
    )


def _events_for_instrument(ledger: Ledger, instrument_id: int) -> list[LedgerEvent]:
    idx = ledger.memo.get("events_by_inst")
    if idx is None:
        built: dict[int, list[LedgerEvent]] = defaultdict(list)
        for ev in ledger.events:
            built[ev.instrument_id].append(ev)
        idx = dict(built)
        ledger.memo["events_by_inst"] = idx
    return idx.get(instrument_id, [])


def portfolio_cashflows(
    ledger: Ledger,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    instrument_id: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    current_value: Decimal | None = None,
    exclude_instruments: frozenset[int] | set[int] = frozenset(),
) -> list[tuple[date, Decimal]]:
    """Extract investor cashflows (negative = invested, positive = withdrawn/terminal).

    `exclude_instruments` leaves out every flow of those instruments (for example ones with an
    unknown cost); `current_value` must then exclude their value too.
    """
    cutoff = end_date or ledger.as_of
    cfs: list[tuple[date, Decimal]] = []

    source = ledger.events if instrument_id is None else _events_for_instrument(ledger, instrument_id)
    for ev in source:
        if ev.trade_date > cutoff:
            continue
        if start_date and ev.trade_date < start_date:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.status == "superseded":
            continue
        if pan and acc.owner_pan != pan:
            continue
        inst = ledger.instruments[ev.instrument_id]
        if instrument_id is not None and inst.id != instrument_id:
            continue
        if inst.id in exclude_instruments:
            continue
        if not inst.matches_bucket(bucket):
            continue

        # Dividend reinvestments and mergers are internal, not external cashflows
        if ev.event_type in INFLOW_TYPES:
            # Money went in on the purchase date, which a user may have entered for an opening balance.
            cfs.append((acquisition_date(ev), -(ev.amount + ev.fees)))
        elif ev.event_type in OUTFLOW_TYPES:
            cfs.append((ev.trade_date, max(ZERO, ev.amount - ev.fees)))
        elif ev.event_type == "INTEREST":
            if inst.kind not in CASH_LEDGER_KINDS and ev.amount > ZERO:
                cfs.append((ev.trade_date, max(ZERO, ev.amount - ev.fees)))

    if current_value is not None and current_value > ZERO:
        cfs.append((cutoff, current_value))
    return cfs


def xirr_for_instrument(
    ledger: Ledger,
    instrument_id: int,
    *,
    pan: str | None = None,
    current_value: Decimal | None = None,
) -> XirrResult:
    cfs = portfolio_cashflows(
        ledger,
        pan=pan,
        instrument_id=instrument_id,
        current_value=current_value,
    )
    return xirr(cfs)


def _inflow_value(ledger: Ledger, ev: LedgerEvent) -> Decimal:
    """Value an inflow brought into the portfolio, for TWR.

    For units whose cost is unknown (a zero-cost transfer, an opening balance) the stored amount is
    not what they were worth, so use their market value on the day when a price exists.
    """
    if not event_facts(ledger, ev).cost_known:
        pt = latest_price(ledger, ev.instrument_id, ev.trade_date, max_step_back_days=45)
        if pt is not None:
            return abs(ev.quantity) * pt.price
    return ev.amount + ev.fees


def _outflow_value(ledger: Ledger, ev: LedgerEvent) -> Decimal:
    """Value an outflow took out of the portfolio, for TWR.

    A transfer out with no amount (a depository debit) still removed units worth their market value,
    the same way `_inflow_value` values a transfer in. A fund merger's outgoing leg is left alone:
    its incoming leg (SWITCH_IN_MERGER) is not an inflow either.
    """
    if ev.event_type == "TRANSFER_OUT" and ev.amount == ZERO and not ev.detail.get("merger"):
        pt = latest_price(ledger, ev.instrument_id, ev.trade_date, max_step_back_days=45)
        if pt is not None:
            return abs(ev.quantity) * pt.price
    return max(ZERO, ev.amount - ev.fees)


def _portfolio_value_on(
    ledger: Ledger,
    target_date: date,
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> tuple[Decimal, Decimal]:
    """Return (market_value, net_invested) on `target_date`."""
    return _portfolio_values_on_dates(ledger, [target_date], pan=pan, bucket=bucket)[0]


def _portfolio_values_on_dates(
    ledger: Ledger,
    dates: list[date],
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> list[tuple[Decimal, Decimal]]:
    """Return (market_value, net_invested) for each sorted unique date using ONE replay pass."""
    if not dates:
        return []
    cps = replay_checkpoints(ledger, dates)

    trade_px_events: dict[int, list[tuple[date, Decimal]]] = defaultdict(list)
    for ev in ledger.events:
        if ev.price > ZERO:
            acc = ledger.accounts.get(ev.account_id)
            if acc is None or acc.status == "superseded":
                continue
            if pan and acc.owner_pan != pan:
                continue
            trade_px_events[ev.instrument_id].append((ev.trade_date, ev.price))

    trade_px_dates: dict[int, list[date]] = {}
    trade_px_vals: dict[int, list[Decimal]] = {}
    for inst_id, pairs in trade_px_events.items():
        pairs.sort(key=lambda x: x[0])
        trade_px_dates[inst_id] = [p[0] for p in pairs]
        trade_px_vals[inst_id] = [p[1] for p in pairs]

    ca_dates_by_inst: dict[int, list[date]] = {}
    for inst_id, cas in ledger.corporate_actions.items():
        ca_ds = sorted(
            ca.ex_date for ca in cas if ca.action_kind in ("SPLIT", "BONUS", "DEMERGER")
        )
        if ca_ds:
            ca_dates_by_inst[inst_id] = ca_ds

    scoped: list[tuple[int, list]] = []
    for (acc_id, inst_id), series in cps.items():
        acc = ledger.accounts.get(acc_id)
        if acc is None or (pan and acc.owner_pan != pan):
            continue
        inst = ledger.instruments[inst_id]
        if not inst.matches_bucket(bucket):
            continue
        scoped.append((inst_id, series))

    out: list[tuple[Decimal, Decimal]] = []
    for i, d in enumerate(dates):
        total_val = ZERO
        total_cost = ZERO
        px_cache: dict[int, Decimal | None] = {}
        for inst_id, series in scoped:
            units, cost, cash_val, known_cost = series[i]
            if cash_val is not None:
                total_val += cash_val
                total_cost += cost
                continue
            if units <= ZERO:
                continue
            # "Invested" counts only lots whose cost is known; an unknown cost is not money in.
            total_cost += known_cost
            if inst_id not in px_cache:
                pt = latest_price(ledger, inst_id, d, max_step_back_days=45)
                if pt is not None:
                    px_cache[inst_id] = pt.price
                else:
                    td_list = trade_px_dates.get(inst_id)
                    t_idx = bisect_right(td_list, d) - 1 if td_list else -1
                    if t_idx >= 0:
                        td = td_list[t_idx]  # type: ignore[index]
                        ca_ds = ca_dates_by_inst.get(inst_id)
                        ca_crosses = (
                            bisect_right(ca_ds, d) > bisect_right(ca_ds, td)
                            if ca_ds
                            else False
                        )
                        px_cache[inst_id] = None if ca_crosses else trade_px_vals[inst_id][t_idx]
                    else:
                        px_cache[inst_id] = None
            px = px_cache[inst_id]
            total_val += units * px if px is not None else cost
        out.append((total_val, total_cost))
    return out


def _downsample(points: list[TwrPoint], max_points: int) -> list[TwrPoint]:
    if max_points < 2 or len(points) <= max_points:
        return points
    step = (len(points) - 1) / (max_points - 1)
    idxs = sorted({round(i * step) for i in range(max_points)} | {0, len(points) - 1})
    return [points[i] for i in idxs]


def _benchmark_instrument_id(ledger: Ledger) -> int | None:
    for inst in ledger.instruments.values():
        if inst.kind == "benchmark" and (inst.ticker == "NIFTY50" or "NIFTY" in inst.name.upper()):
            return inst.id
    return None


def _sample_dates(start: date, end: date, flow_dates: set[date]) -> list[date]:
    """Generate monthly sample dates plus cashflow dates and endpoints."""
    dates: set[date] = {start, end}
    cur = date(start.year, start.month, 1)
    while cur <= end:
        # Month-end or 15th
        nxt = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
        month_end = nxt - timedelta(days=1)
        if start <= month_end <= end:
            dates.add(month_end)
        cur = nxt
    for fd in flow_dates:
        if start <= fd <= end:
            dates.add(fd)
    return sorted(dates)


def _annualised_twr_pct(factor: Decimal, span_days: int) -> Decimal | None:
    """Annualise a TWR growth factor; None when the result is not a finite number."""
    try:
        if span_days <= 0:
            return None
        total_factor = float(factor)
        if not math.isfinite(total_factor) or total_factor <= 0:
            return None
        ann_rate = (total_factor ** (365.0 / span_days)) - 1.0
        if not math.isfinite(ann_rate):
            return None
        pct = Decimal(str(round(ann_rate * 100.0, 1)))
    except (DecimalException, OverflowError, ValueError):
        return None
    return pct if pct.is_finite() else None


def twr_and_series(
    ledger: Ledger,
    start: date,
    end: date,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    max_points: int | None = None,
) -> TwrSeries:
    """Compute chain-linked TWR across cashflow boundaries and compare against Nifty 50.

    `max_points` only thins the returned chart series; the headline TWR always uses every
    cashflow boundary.
    """
    # Group external cashflows by date
    flows_by_date: dict[date, Decimal] = defaultdict(Decimal)
    first_event_date: date | None = None
    for ev in ledger.events:
        if ev.trade_date > end:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.status == "superseded":
            continue
        if pan and acc.owner_pan != pan:
            continue
        inst = ledger.instruments[ev.instrument_id]
        if not inst.matches_bucket(bucket):
            continue
        if first_event_date is None or ev.trade_date < first_event_date:
            first_event_date = ev.trade_date
        if ev.event_type in INFLOW_TYPES:
            flows_by_date[ev.trade_date] += _inflow_value(ledger, ev)
        elif ev.event_type in OUTFLOW_TYPES:
            flows_by_date[ev.trade_date] -= _outflow_value(ledger, ev)
        elif ev.event_type == "INTEREST":
            if inst.kind not in CASH_LEDGER_KINDS and ev.amount > ZERO:
                flows_by_date[ev.trade_date] -= max(ZERO, ev.amount - ev.fees)

    if first_event_date is None:
        return TwrSeries(twr_pct=None, annualised=False, benchmark_twr_pct=None, points=[])

    eff_start = max(start, first_event_date)
    if eff_start >= end:
        val, inv = _portfolio_value_on(ledger, end, pan=pan, bucket=bucket)
        try:
            with localcontext() as ctx:
                ctx.prec = 120
                ctx.Emax = 999_999_999
                ctx.Emin = -999_999_999
                point = TwrPoint(
                    as_of=end,
                    portfolio_value=val.quantize(Decimal("0.01")),
                    invested=inv.quantize(Decimal("0.01")),
                    twr_pct=ZERO,
                    benchmark_pct=None,
                )
        except (DecimalException, OverflowError, ValueError):
            return TwrSeries(twr_pct=None, annualised=False, benchmark_twr_pct=None, points=[])
        return TwrSeries(
            twr_pct=ZERO,
            annualised=False,
            benchmark_twr_pct=None,
            points=[point],
        )

    dates = _sample_dates(eff_start, end, set(flows_by_date.keys()))
    bench_id = _benchmark_instrument_id(ledger)
    bench_start = (
        latest_price(ledger, bench_id, eff_start, max_step_back_days=15) if bench_id else None
    )
    if bench_id and bench_start is None:
        for bp in ledger.prices_by_inst.get(bench_id, []):
            if bp.as_of >= eff_start:
                bench_start = bp
                break

    try:
        # Use a wide local context so chain-linking many large (but accepted) flows cannot raise
        # decimal.InvalidOperation in quantize or overflow float conversion while reading the
        # dashboard. If it still overflows, report TWR as unknown instead of a made-up figure.
        with localcontext() as ctx:
            ctx.prec = 120
            ctx.Emax = 999_999_999
            ctx.Emin = -999_999_999
            cumulative_factor = Decimal("1")
            prev_val = ZERO
            points: list[TwrPoint] = []
            values = _portfolio_values_on_dates(ledger, dates, pan=pan, bucket=bucket)

            for i, d in enumerate(dates):
                val, inv = values[i]
                if i > 0:
                    net_flow = flows_by_date.get(d, ZERO)
                    if prev_val > ZERO:
                        sub_return = (val - net_flow) / prev_val
                        if sub_return > ZERO:
                            cumulative_factor *= sub_return
                prev_val = val

                bench_pct: Decimal | None = None
                if bench_id and bench_start and bench_start.price > ZERO and d >= bench_start.as_of:
                    b_pt = latest_price(ledger, bench_id, d, max_step_back_days=15)
                    if b_pt is not None:
                        bench_pct = ((b_pt.price / bench_start.price - Decimal("1")) * HUNDRED).quantize(
                            Decimal("0.1")
                        )

                twr_so_far = ((cumulative_factor - Decimal("1")) * HUNDRED).quantize(Decimal("0.1"))
                points.append(
                    TwrPoint(
                        as_of=d,
                        portfolio_value=val.quantize(Decimal("0.01")),
                        invested=inv.quantize(Decimal("0.01")),
                        twr_pct=twr_so_far,
                        benchmark_pct=bench_pct,
                    )
                )

            span_days = (end - eff_start).days
            annualised = span_days >= 365
            if annualised:
                headline_twr = _annualised_twr_pct(cumulative_factor, span_days)
                if headline_twr is None:
                    # Unknown, never a made-up figure such as Infinity.
                    raise OverflowError("Annualised TWR is not finite.")
            else:
                headline_twr = ((cumulative_factor - Decimal("1")) * HUNDRED).quantize(Decimal("0.1"))

            bench_headline: Decimal | None = None
            if bench_id and bench_start and bench_start.price > ZERO:
                b_end = latest_price(ledger, bench_id, end, max_step_back_days=15)
                if b_end is not None and b_end.as_of >= bench_start.as_of:
                    bench_span_days = (b_end.as_of - bench_start.as_of).days
                    ratio = float(b_end.price / bench_start.price)
                    if annualised and bench_span_days > 0 and ratio > 0:
                        if math.isfinite(ratio):
                            b_ann = (ratio ** (365.0 / bench_span_days)) - 1.0
                            bench_headline = (
                                Decimal(str(round(b_ann * 100.0, 1)))
                                if math.isfinite(b_ann)
                                else None
                            )
                        else:
                            bench_headline = None
                    elif bench_span_days == 0:
                        bench_headline = ZERO
                    else:
                        bench_headline = ((b_end.price / bench_start.price - Decimal("1")) * HUNDRED).quantize(
                            Decimal("0.1")
                        )

            return TwrSeries(
                twr_pct=headline_twr,
                annualised=annualised,
                benchmark_twr_pct=bench_headline,
                points=_downsample(points, max_points) if max_points else points,
            )
    except (DecimalException, OverflowError, ValueError):
        return TwrSeries(twr_pct=None, annualised=False, benchmark_twr_pct=None, points=[])


@dataclass(frozen=True, slots=True)
class PortfolioTotals:
    """Net worth, invested, gain and XIRR for a list of holdings, without made-up costs.

    `net_worth` values every priced holding. Invested and gain cover only holdings whose cost is
    known and which have a price. A holding with no price counts in `unpriced_count` only, whatever
    its cost; `cost_unknown_count`/`cost_unknown_value` cover only priced holdings with an unknown
    cost. XIRR also needs every purchase date, so it leaves out any instrument with an unknown cost
    or date anywhere in its history (`xirr_excluded_count`).
    See core/ledger/quality.py. Web and MCP both use this.
    """

    net_worth: Decimal | None
    invested: Decimal | None
    gain: Decimal | None
    gain_pct: Decimal | None
    cost_unknown_count: int
    cost_unknown_value: Decimal
    unpriced_count: int
    xirr: XirrResult
    xirr_excluded_count: int
    xirr_date_unknown_count: int = 0


def _portfolio_totals_impl(
    ledger: Ledger,
    holdings_list: list,
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> PortfolioTotals:
    from chavanni.core.ledger.engine import instruments_with_unknown_acquisition

    valued = [h for h in holdings_list if h.market_value is not None]
    unpriced_h = [h for h in holdings_list if h.market_value is None]
    net_worth: Decimal | None = sum((h.market_value for h in valued), ZERO)
    if holdings_list and not valued:
        net_worth = None

    # A holding with no price counts only in unpriced_count, whatever its cost; unknown cost
    # then counts only priced holdings, and its value is the value of those priced holdings.
    cost_unknown_h = [
        h for h in holdings_list if h.market_value is not None and h.cost_basis is None
    ]
    cost_unknown_any_h = [h for h in holdings_list if h.cost_basis is None]
    # Invested and gain cover exactly the priced holdings whose cost is known: an unpriced
    # holding's cost is left out too, never subtracted from the gain as a made-up loss.
    eligible = [h for h in valued if h.cost_basis is not None]
    invested: Decimal | None = (
        sum((h.cost_basis for h in eligible if h.cost_basis is not None), ZERO)
        if eligible or not holdings_list
        else None
    )
    gain: Decimal | None = None
    if net_worth is not None and invested is not None and eligible:
        gain = sum((h.market_value for h in eligible if h.market_value is not None), ZERO) - invested
    gain_pct = (gain / invested * HUNDRED) if gain is not None and invested and invested > ZERO else None

    unknown_insts = instruments_with_unknown_acquisition(ledger, pan=pan)
    xirr_excluded = [h for h in holdings_list if h.cost_basis is None or h.instrument_id in unknown_insts]
    xirr_date_unknown_count = sum(
        1
        for h in holdings_list
        if h.market_value is not None
        and h.cost_basis is not None
        and h.instrument_id in unknown_insts
    )
    xirr_value = (
        sum((h.market_value for h in valued if h.instrument_id not in unknown_insts and h.cost_basis is not None), ZERO)
        if net_worth is not None
        else None
    )
    cfs = portfolio_cashflows(
        ledger,
        pan=pan,
        bucket=bucket,
        current_value=xirr_value,
        exclude_instruments=unknown_insts | {h.instrument_id for h in cost_unknown_any_h},
    )
    return PortfolioTotals(
        net_worth=net_worth,
        invested=invested,
        gain=gain,
        gain_pct=gain_pct,
        cost_unknown_count=len(cost_unknown_h),
        cost_unknown_value=sum((h.market_value or ZERO for h in cost_unknown_h), ZERO),
        unpriced_count=len(unpriced_h),
        xirr=xirr(cfs),
        xirr_excluded_count=len(xirr_excluded),
        xirr_date_unknown_count=xirr_date_unknown_count,
    )


def portfolio_totals(
    ledger: Ledger,
    holdings_list: list,
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> PortfolioTotals:
    """Net worth, invested, gain and XIRR for a list of holdings, without made-up costs.

    `net_worth` values every priced holding. Invested and gain cover only holdings whose cost is
    known and which have a price. A holding with no price counts in `unpriced_count` only, whatever
    its cost; `cost_unknown_count`/`cost_unknown_value` cover only priced holdings with an unknown
    cost. XIRR also needs every purchase date, so it leaves out any instrument with an unknown cost
    or date anywhere in its history (`xirr_excluded_count`).
    See core/ledger/quality.py. Web and MCP both use this.
    """
    with localcontext() as ctx:
        # Accepted 15-digit edits can push products past the default 28-digit context; TWR/XIRR
        # still report unknown if they overflow, while totals stay computable.
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        return _portfolio_totals_impl(ledger, holdings_list, pan=pan, bucket=bucket)


@dataclass(frozen=True, slots=True)
class DayChangeSummary:
    """Portfolio day change over exactly the holdings that have a day change.

    `change_pct` divides by the previous value of those holdings only (`units * previous price`),
    never by total net worth, so one-NAV funds, unpriced holdings and cash-ledger buckets do not
    dilute it. `dates` are the distinct latest price dates of the contributing holdings.
    """

    change: Decimal | None
    change_pct: Decimal | None
    holdings_count: int
    dates: tuple[date, ...]


def day_change_summary(holdings_list: list[HoldingSummary]) -> DayChangeSummary:
    with localcontext() as ctx:
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        contributors = [
            h
            for h in holdings_list
            if h.day_change is not None and h.prev_close is not None and h.prev_close > ZERO
        ]
        if not contributors:
            return DayChangeSummary(change=None, change_pct=None, holdings_count=0, dates=())
        change = sum(
            (h.day_change for h in contributors if h.day_change is not None), ZERO
        )
        previous_value = sum(
            (h.units * h.prev_close for h in contributors if h.prev_close is not None), ZERO
        )
        pct = (change / previous_value * HUNDRED) if previous_value > ZERO else None
        dates = tuple(sorted({h.price_date for h in contributors if h.price_date is not None}))
        return DayChangeSummary(
            change=change, change_pct=pct, holdings_count=len(contributors), dates=dates
        )
