"""Pure-Python XIRR solver and chain-linked Time-Weighted Return (TWR) engine."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, DecimalException, localcontext
from fractions import Fraction
from itertools import accumulate

from chavanni.core.analytics.family_gifts import FamilyGiftMatch, match_family_gifts
from chavanni.core.benchmark import benchmark_label
from chavanni.core.ledger.cash import is_summary_deposit
from chavanni.core.ledger.engine import (
    ACQUISITION_EVENTS,
    CASH_LEDGER_KINDS,
    HELD_UNITS_MIN,
    accounts_straddling_splits,
    acquisition_date,
    connected_shares,
    event_facts,
    events_for_instrument,
    latest_close_withheld_for_split,
    latest_price,
    latest_price_status,
    price_after,
    price_after_status,
    price_on,
    price_on_status,
    priced_per_account,
    replay_checkpoints,
    replay_lots,
    splits_over_held_units,
    statement_balance_adds_nothing,
    units_added_by_split,
    unrecorded_split_instruments,
)
from chavanni.core.ledger.models import (
    HUNDRED,
    ZERO,
    CashBalanceState,
    ClosedLotMatch,
    HoldingSummary,
    Ledger,
    LedgerEvent,
    MatchedMove,
    OpenLot,
    ReplayResult,
    UnmatchedDisposal,
    normalize_currency,
    require_rupee_ledger,
)
from chavanni.core.ledger.quality import (
    CORPORATE_ACTION_SIDE,
    COST_UNKNOWN,
    DISPOSAL_VALUE_UNKNOWN,
    FD_BALANCE_ESTIMATED,
    FD_SNAPSHOT_ONLY,
    FX_RATE_MISSING,
    GIFT_MATCH_AMBIGUOUS,
    NPS_SCHEME_CHANGE,
    PRICE_MISSING,
    PROVIDENT_INVESTED_UNKNOWN,
    PURCHASE_DATE_UNKNOWN,
    RETURN_LEFT_OUT_LABELS,
    SALE_PRICE_UNKNOWN,
    TWR_LEFT_OUT_REASONS,
    UNMATCHED_DISPOSAL,
    UNRECORDED_US_SPLIT,
)
from chavanni.core.ledger.settlement import event_source_natural_key, is_market_sale
from chavanni.core.rsu import rsu_linked_vest_key

INFLOW_TYPES = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "SWITCH_IN",
        "SWITCH_IN_MERGER",
        "SGB_ISSUE",
        "CONTRIBUTION",
        "TRANSFER_IN",
        "RSU_VEST",
    }
)
# Units that arrive without money moving on the row's day: a statement opening balance, a
# transfer/gift credit or a fund-merger allotment. In TWR they enter at market value (#164).
NO_MONEY_ARRIVAL_TYPES = frozenset({"OPENING_LOT", "TRANSFER_IN", "SWITCH_IN_MERGER"})
OUTFLOW_TYPES = frozenset(
    {
        "SELL",
        "SWITCH_OUT",
        "SWITCH_OUT_MERGER",
        "REDEMPTION",
        "WITHDRAWAL",
        "DIVIDEND",
        "TRANSFER_OUT",
    }
)
# Flows that arrive without cash: they can't have been paid for by a sale the same day.
_CASHLESS_FLOW_TYPES = NO_MONEY_ARRIVAL_TYPES | {"RSU_VEST", "TRANSFER_OUT", "SWITCH_OUT_MERGER"}
_MERGER_TEXT_RE = re.compile(
    r"\b(?:merger|merged|amalgamation|amalgamated|amalgamating|scheme\s+merger)\b",
    re.IGNORECASE,
)


def _replay_for(ledger: Ledger, cutoff: date | None = None) -> ReplayResult:
    """The replay up to `cutoff`, kept with the ledger: the returns of every holding need it."""
    cut = cutoff or ledger.as_of
    key = ("returns_replay", cut)
    rep = ledger.memo.get(key)
    if rep is None:
        rep = ledger.memo[key] = replay_lots(ledger, cut)
    return rep


def _matched_moves_for(ledger: Ledger, cutoff: date | None = None):
    """Replay-derived matched moves (cost carries) for `cutoff`, cached in the ledger memo."""
    cut = cutoff or ledger.as_of
    key = ("matched_moves", cut)
    moves = ledger.memo.get(key)
    if moves is None:
        moves = _replay_for(ledger, cut).matched_moves
    return tuple(moves)


def _suppressed_share_credit_ids(replay: ReplayResult | None) -> set[int]:
    """Statement credits of a new company that its merger/demerger action already explains."""
    if replay is None:
        return set()
    out: set[int] = set()
    remaining = getattr(replay, "statement_share_credit_remaining_units", {}) or {}
    for event_id in getattr(replay, "matched_statement_share_credits", {}) or {}:
        if remaining.get(event_id, ZERO) <= ZERO:
            out.add(int(event_id))
    return out


def _merger_out_event(ev: LedgerEvent) -> bool:
    if ev.event_type == "SWITCH_OUT_MERGER":
        return True
    if ev.event_type != "TRANSFER_OUT":
        return False
    detail = ev.detail if isinstance(ev.detail, dict) else {}
    if detail.get("merger"):
        return True
    text = " ".join(
        str(detail.get(key) or "")
        for key in ("description", "narration", "transfer_reason")
    )
    return bool(text and _MERGER_TEXT_RE.search(text))


def _uncertain_merged_holdings(
    ledger: Ledger,
    cutoff: date,
    moves,
    *,
    pan: str | None = None,
) -> set[int]:
    """Merged holdings whose own cost cannot safely count as money in.

    A known-cost `SWITCH_IN_MERGER` row entered by the user counts as money in only when no
    other merged-out fund without a matched partner exists for that person. If one exists, the
    old fund could be that one, so only the merged holding is left out of XIRR (with a reason);
    no other holding is ever left out and no old fund is guessed by date or amount.
    """
    from chavanni.core.ledger.moves import FUND_MERGER_MATCH_DAYS

    key = ("uncertain_merged", cutoff, pan)
    cached = ledger.memo.get(key)
    if cached is not None and cached[0] == moves:
        return cached[1]
    out: set[int] = set()
    matched_in = {
        mv.in_event_id for mv in moves if mv.kind == "fund_merger" and mv.cost_known
    }
    matched_out = {
        mv.out_event_id for mv in moves if mv.kind == "fund_merger" and mv.cost_known
    }
    incoming = [
        ev
        for ev in ledger.events
        if ev.trade_date <= cutoff
        and ev.event_type == "SWITCH_IN_MERGER"
        and ev.id not in matched_in
        and event_facts(ledger, ev).cost_known
    ]
    accounts = ledger.accounts
    for in_ev in incoming:
        in_acc = accounts.get(in_ev.account_id)
        if in_acc is None or (pan and in_acc.owner_pan != pan):
            continue
        in_inst = ledger.instruments.get(in_ev.instrument_id)
        if in_inst is None or in_inst.kind != "mutual_fund":
            continue
        candidate = False
        for ev in ledger.events:
            if ev.instrument_id == in_ev.instrument_id:
                continue
            if ev.id in matched_in or ev.id in matched_out:
                continue
            if not _merger_out_event(ev):
                continue
            if not 0 <= (in_ev.trade_date - ev.trade_date).days <= FUND_MERGER_MATCH_DAYS:
                continue
            inst = ledger.instruments.get(ev.instrument_id)
            if inst is None or inst.kind != "mutual_fund":
                continue
            acc = accounts.get(ev.account_id)
            if acc is None or acc.status == "superseded" or acc.superseded_by is not None:
                continue
            if pan and acc.owner_pan != pan:
                continue
            if acc.owner_pan and in_acc.owner_pan and acc.owner_pan != in_acc.owner_pan:
                continue
            candidate = True
            break
        if candidate:
            out.add(int(in_ev.instrument_id))
    ledger.memo[key] = (moves, out)
    return out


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
    twr_pct: Decimal | None  # None when no return can be linked (see `twr_and_series`)
    benchmark_pct: Decimal | None


@dataclass(frozen=True, slots=True)
class TwrSeries:
    twr_pct: Decimal | None
    annualised: bool
    benchmark_twr_pct: Decimal | None
    points: list[TwrPoint]
    # What the benchmark figures are to be called; None without one. See `core/benchmark.py`.
    benchmark_label: str | None = None
    # Counted instruments whose value at the start or on a cash-flow day comes from a much older
    # price, as when their history was never downloaded. The days between don't change the return.
    old_price_ids: frozenset[int] = frozenset()
    # Instruments excluded from TWR because an FX rate was missing on a required date (start, end,
    # a flow date, or the day before an inflow), paired with each instrument's earliest missing date.
    fx_excluded_ids: frozenset[int] = frozenset()
    fx_missing_dates: Mapping[int, date] = field(default_factory=dict)
    # Instruments excluded from TWR because a required date has units no price fits, after a
    # split that isn't recorded.
    split_excluded_ids: frozenset[int] = frozenset()
    # Likewise where a split is recorded, but off its listed day, so a required date has no usable
    # price. None of these is also in `split_excluded_ids`.
    split_date_ids: frozenset[int] = frozenset()


def merge_twr_period_exclusions(
    left_out: ReturnsLeftOut,
    totals_left_out_counts: list[tuple[str, int]] | tuple[tuple[str, int], ...],
    twr_res: TwrSeries,
) -> tuple[int, list[tuple[str, int]]]:
    """Add what TWR left out for its period (FX rate, split) to the portfolio left-out counts."""
    from chavanni.core.ledger.quality import FX_RATE_MISSING

    combined_twr_count = len(
        set(left_out.twr_ids)
        | twr_res.fx_excluded_ids
        | twr_res.split_excluded_ids
        | twr_res.split_date_ids
    )
    extra_fx = set(twr_res.fx_excluded_ids) - set(left_out.twr_ids)
    # One that XIRR leaves out for the same reason is counted already.
    extra_split = {
        i
        for i in twr_res.split_excluded_ids
        if UNRECORDED_US_SPLIT not in left_out.reasons.get(i, ())
    }
    extra_date = {
        i for i in twr_res.split_date_ids if PRICE_MISSING not in left_out.reasons.get(i, ())
    }
    counts_map = dict(totals_left_out_counts)
    for code, ids in (
        (FX_RATE_MISSING, extra_fx),
        (UNRECORDED_US_SPLIT, extra_split),
        (PRICE_MISSING, extra_date),
    ):
        if ids:
            counts_map[code] = counts_map.get(code, 0) + len(ids)
    return combined_twr_count, list(counts_map.items())


def _xnpv_deriv_scaled(
    u: float, pts: list[tuple[float, float]], order: int = 0
) -> tuple[float, float]:
    """Return `(exp(-m) * g^(order)(u), scale)` for `g(u) = sum(c_i * exp(-u * t_i))`.

    Factoring out `m = max(-u * t_i)` avoids float overflow/underflow for any horizon `t_i`
    and rate `u = ln(1 + r)` while keeping the exact signs and zeros of `g^(order)(u)`.
    """
    m = max(-u * t for t, _ in pts)
    val = 0.0
    scale = 0.0
    for t, c in pts:
        e = math.exp(-u * t - m)
        coeff = c * ((-t) ** order) if order else c
        term = coeff * e
        val += term
        scale += abs(term)
    return val, scale


def _eval_xnpv_decimal(
    u_d: Decimal, t_dec: list[tuple[Decimal, Decimal]]
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Evaluate `(g_scaled, g'_scaled, g''_scaled, scale)` in the caller's Decimal context."""
    m = max(-u_d * t for t, _ in t_dec)
    g = ZERO
    gp = ZERO
    gpp = ZERO
    sc = ZERO
    for t, c in t_dec:
        e = (-u_d * t - m).exp()
        term = c * e
        g += term
        gp -= t * term
        gpp += t * t * term
        sc += abs(term)
    return g, gp, gpp, sc


def _eval_point_decimal(
    u_d: Decimal, norm_dec: list[tuple[int, Decimal]]
) -> tuple[Decimal, Decimal] | None:
    """Evaluate `(g_scaled, scale)` at exact Decimal `u_d` in 60-digit precision."""
    try:
        with localcontext() as ctx:
            ctx.prec = 60
            ctx.Emax = 999_999_999
            ctx.Emin = -999_999_999
            t_dec = [(Decimal(days) / Decimal(365), c) for days, c in norm_dec]
            g, _gp, _gpp, sc = _eval_xnpv_decimal(u_d, t_dec)
            return g, sc
    except (DecimalException, OverflowError, ValueError):
        return None


def _confirm_zero_decimal(
    u_val: float, norm_dec: list[tuple[int, Decimal]], *, exact_u: Decimal | None = None
) -> tuple[float | None, float | None]:
    """Check whether `u_val` (or `exact_u`) is a genuine zero of `g(u)` in 60-digit Decimal.

    Returns `(confirmed_u, decimal_sign_float)`. When not an exact zero, `decimal_sign_float`
    preserves the true non-zero sign so adjacent intervals can still bracket a nearby root.
    """
    u_d = exact_u if exact_u is not None else Decimal(str(u_val))
    res = _eval_point_decimal(u_d, norm_dec)
    if res is None:
        return None, None
    g, sc = res
    if sc > ZERO and abs(g) <= Decimal("1e-40") * sc:
        return float(u_d), 0.0
    return None, (1.0 if g > ZERO else (-1.0 if g < ZERO else 0.0))


def _confirm_tangent_root_decimal(
    u_init: float, norm_dec: list[tuple[int, Decimal]], u_min: float, u_max: float
) -> float | None:
    """Confirm a candidate tangent (even-multiplicity) root at `g'(u) = 0` in 60-digit Decimal.

    Prevents float64 rounding near a local extremum from inventing a root when none exists
    (e.g. `[-100, 220, -121.000000001]`), while accepting exact repeated roots (`[-100, 220, -121]`).
    Odd-multiplicity roots cross zero and are resolved precisely by `_bisect_xnpv_decimal`.
    """
    try:
        with localcontext() as ctx:
            ctx.prec = 60
            ctx.Emax = 999_999_999
            ctx.Emin = -999_999_999
            t_dec = [(Decimal(days) / Decimal(365), c) for days, c in norm_dec]
            u_d = Decimal(str(u_init))
            lo_d = Decimal(str(max(u_min, u_init - 0.1)))
            hi_d = Decimal(str(min(u_max, u_init + 0.1)))
            for _ in range(40):
                g, gp, gpp, sc = _eval_xnpv_decimal(u_d, t_dec)
                if gpp == ZERO:
                    break
                step = gp / gpp
                nxt = u_d - step
                if nxt < lo_d or nxt > hi_d:
                    break
                u_d = nxt
                if abs(step) < Decimal("1e-45"):
                    break
            g, _gp, _gpp, sc = _eval_xnpv_decimal(u_d, t_dec)
            if sc > ZERO and abs(g) <= Decimal("1e-40") * sc:
                # Only treat as a tangent root if g does not change sign across u_d;
                # odd-multiplicity roots (e.g. 3rd/5th order) cross zero cleanly in bisection.
                eps = Decimal("1e-6")
                g_left, _, _, _ = _eval_xnpv_decimal(max(lo_d, u_d - eps), t_dec)
                g_right, _, _, _ = _eval_xnpv_decimal(min(hi_d, u_d + eps), t_dec)
                if g_left * g_right >= ZERO:
                    return float(u_d)
    except (DecimalException, OverflowError, ValueError):
        return None
    return None


def _bisect_xnpv_decimal(
    lo: float,
    hi: float,
    norm_dec: list[tuple[int, Decimal]],
    *,
    lo_dec: Decimal | None = None,
    hi_dec: Decimal | None = None,
) -> float | None:
    """Verify a genuine sign change on `[lo, hi]` and bisect to high precision in 60-digit Decimal.

    Filters out spurious float64 rounding sign flips around high-order roots (e.g. multiplicity 5)
    while resolving arbitrarily close distinct roots accurately.
    """
    try:
        with localcontext() as ctx:
            ctx.prec = 60
            ctx.Emax = 999_999_999
            ctx.Emin = -999_999_999
            t_dec = [(Decimal(days) / Decimal(365), c) for days, c in norm_dec]
            lo_d = lo_dec if lo_dec is not None else Decimal(str(lo))
            hi_d = hi_dec if hi_dec is not None else Decimal(str(hi))
            glo, _, _, slo = _eval_xnpv_decimal(lo_d, t_dec)
            ghi, _, _, shi = _eval_xnpv_decimal(hi_d, t_dec)
            if slo > ZERO and abs(glo) <= Decimal("1e-40") * slo:
                return float(lo_d)
            if shi > ZERO and abs(ghi) <= Decimal("1e-40") * shi:
                return float(hi_d)
            if glo * ghi >= ZERO:
                return None
            for _ in range(90):
                mid_d = (lo_d + hi_d) / Decimal(2)
                gmid, _, _, _ = _eval_xnpv_decimal(mid_d, t_dec)
                if gmid == ZERO or (hi_d - lo_d) < Decimal("1e-20"):
                    return float(mid_d)
                if glo * gmid < ZERO:
                    hi_d = mid_d
                else:
                    lo_d, glo = mid_d, gmid
            return float((lo_d + hi_d) / Decimal(2))
    except (DecimalException, OverflowError, ValueError):
        return None


def _bisect_xnpv_deriv(
    pts: list[tuple[float, float]], lo: float, hi: float, flo: float, order: int
) -> float:
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        fmid, sc = _xnpv_deriv_scaled(mid, pts, order)
        if not math.isfinite(fmid):
            break
        if (sc > 0.0 and abs(fmid) <= 1e-14 * sc) or (hi - lo) < 1e-14:
            return mid
        if flo * fmid < 0.0:
            hi = mid
        else:
            lo, flo = mid, fmid
    return 0.5 * (lo + hi)


def _find_xnpv_zeros(
    pts: list[tuple[float, float]],
    grid: list[float],
    order: int,
    max_order: int,
    norm_dec: list[tuple[int, Decimal]],
    u_min: float,
    u_max: float,
) -> list[float]:
    """Recursively isolate zeros of `g^(order)(u)` using higher-derivative critical points."""
    if order < max_order:
        crits = _find_xnpv_zeros(pts, grid, order + 1, max_order, norm_dec, u_min, u_max)
        sample_u = sorted(set(grid) | set(crits))
    else:
        crits = []
        sample_u = grid

    vals = [_xnpv_deriv_scaled(u, pts, order) for u in sample_u]
    crit_set = set(crits)
    roots: list[float] = []
    confirmed_zeros: set[int] = set()
    u_min_dec: Decimal | None = None
    u_max_dec: Decimal | None = None
    if order == 0:
        with localcontext() as ctx:
            ctx.prec = 60
            u_min_dec = Decimal("1e-6").ln()
            u_max_dec = Decimal("101").ln()

    for idx, (u, (f, sc)) in enumerate(zip(sample_u, vals, strict=True)):
        if not math.isfinite(f) or sc <= 0.0:
            continue
        if order == 0:
            if u in crit_set and abs(f) <= 1e-8 * sc:
                confirmed = _confirm_tangent_root_decimal(u, norm_dec, u_min, u_max)
                if confirmed is not None:
                    roots.append(confirmed)
                    confirmed_zeros.add(idx)
                    continue
            if abs(f) <= 1e-12 * sc:
                exact_u = (
                    u_min_dec
                    if idx == 0
                    else (u_max_dec if idx == len(sample_u) - 1 else None)
                )
                confirmed, dec_sign = _confirm_zero_decimal(u, norm_dec, exact_u=exact_u)
                if confirmed is not None:
                    roots.append(confirmed)
                    confirmed_zeros.add(idx)
                elif dec_sign is not None and dec_sign != 0.0:
                    # Replace float64 cancellation zero with the true Decimal sign so an
                    # adjacent interval still brackets a nearby root.
                    vals[idx] = (dec_sign * 1e-15 * sc, sc)
        elif abs(f) <= 1e-13 * sc:
            roots.append(u)

    for i in range(len(sample_u) - 1):
        if i in confirmed_zeros or (i + 1) in confirmed_zeros:
            continue
        f0, s0 = vals[i]
        f1, s1 = vals[i + 1]
        if not (math.isfinite(f0) and math.isfinite(f1)):
            continue
        if f0 * f1 < 0.0:
            if order == 0 and (
                (s0 > 0.0 and abs(f0) < 1e-9 * s0) or (s1 > 0.0 and abs(f1) < 1e-9 * s1)
            ):
                dec_root = _bisect_xnpv_decimal(
                    sample_u[i],
                    sample_u[i + 1],
                    norm_dec,
                    lo_dec=u_min_dec if i == 0 else None,
                    hi_dec=u_max_dec if i + 1 == len(sample_u) - 1 else None,
                )
                if dec_root is not None:
                    roots.append(dec_root)
            else:
                roots.append(_bisect_xnpv_deriv(pts, sample_u[i], sample_u[i + 1], f0, order))
    return sorted(roots)


def _total_if_at_most_one_root(amounts: list[Decimal]) -> Fraction | None:
    """The exact total of date-netted nonzero flows whose running totals allow only one XIRR root.

    None means unproven. The first flow must be money out, the last money in, and no earlier
    running total above zero. Value the flows at the last date at daily growth g and sum by parts.
    With a total of zero or more, the value is positive for g < 1; from g = 1 up every balance
    along the way stays owed, so the value falls strictly. A total below zero keeps it negative
    from g = 1 up. For g < 1 value them at the first money in instead, with q = 1/g: what came
    before rises strictly with q, and what came after cannot fall if each later suffix is >= 0.
    """
    flows = [Fraction(amount) for amount in amounts]
    totals = list(accumulate(flows))
    if flows[0] > 0 or flows[-1] < 0 or any(total > 0 for total in totals[:-1]):
        return None
    first_in = next(i for i, flow in enumerate(flows) if flow > 0)
    # Each suffix after the first money in is >= 0 when no running total from there tops the last.
    if totals[-1] >= 0 or all(total <= totals[-1] for total in totals[first_in:-1]):
        return totals[-1]
    return None


def xirr(cashflows: list[tuple[date, Decimal]]) -> XirrResult:
    """Compute money-weighted XIRR in pure Python.

    Refuses to annualise when span < 365 days (returns simple return with annualised=False)
    and flags streams that actually have multiple distinct real roots.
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
                multi_root_warning=False,
            )
        return XirrResult(
            rate_pct=simple_pct,
            annualised=False,
            multi_root_warning=False,
        )

    # Normalise amounts in Decimal first so extreme scales (1e400 / 1e-400) stay finite in float64.
    max_abs = max(abs(amt) for _, amt in filtered)
    with localcontext() as ctx:
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        norm_dec = [((d - start_d).days, amt / max_abs) for d, amt in filtered]
    pts = [(days / 365.0, float(val)) for days, val in norm_dec if float(val) != 0.0]
    if len(pts) < 2 or not (any(c > 0.0 for _, c in pts) and any(c < 0.0 for _, c in pts)):
        return XirrResult(rate_pct=None, annualised=True, multi_root_warning=False)

    signs = [1 if amt > 0.0 else -1 for _, amt in pts]
    sign_changes = sum(1 for i in range(1, len(signs)) if signs[i] != signs[i - 1])

    # Search r in [-99.9999%, +10,000%] using log-factor u = ln(1 + r).
    u_min = math.log(1e-6)
    u_max = math.log(101.0)
    raw_roots: list[float] = []

    # One sign change means at most one root (Descartes/Laguerre). The running totals can prove it
    # for more changes, unless a flow too small for float64 was dropped from `pts`.
    proven_total = (
        _total_if_at_most_one_root([amt for _, amt in filtered])
        if sign_changes > 1 and len(pts) == len(norm_dec)
        else None
    )
    if sign_changes == 1 or proven_total is not None:
        with localcontext() as ctx:
            ctx.prec = 60
            u_min_dec = Decimal("1e-6").ln()
            u_max_dec = Decimal("101").ln()
        f_lo, s_lo = _xnpv_deriv_scaled(u_min, pts, 0)
        f_hi, s_hi = _xnpv_deriv_scaled(u_max, pts, 0)
        if math.isfinite(f_lo) and s_lo > 0.0 and abs(f_lo) <= 1e-12 * s_lo:
            confirmed, dec_sign = _confirm_zero_decimal(u_min, norm_dec, exact_u=u_min_dec)
            if confirmed is not None:
                raw_roots.append(confirmed)
            elif dec_sign is not None and dec_sign != 0.0:
                f_lo = dec_sign * 1e-15 * s_lo
        if not raw_roots and math.isfinite(f_hi) and s_hi > 0.0 and abs(f_hi) <= 1e-12 * s_hi:
            confirmed, dec_sign = _confirm_zero_decimal(u_max, norm_dec, exact_u=u_max_dec)
            if confirmed is not None:
                raw_roots.append(confirmed)
            elif dec_sign is not None and dec_sign != 0.0:
                f_hi = dec_sign * 1e-15 * s_hi
        if not raw_roots and math.isfinite(f_lo) and math.isfinite(f_hi) and f_lo * f_hi < 0.0:
            if (s_lo > 0.0 and abs(f_lo) < 1e-9 * s_lo) or (
                s_hi > 0.0 and abs(f_hi) < 1e-9 * s_hi
            ):
                dec_root = _bisect_xnpv_decimal(
                    u_min, u_max, norm_dec, lo_dec=u_min_dec, hi_dec=u_max_dec
                )
                if dec_root is not None:
                    raw_roots.append(dec_root)
            else:
                raw_roots.append(_bisect_xnpv_deriv(pts, u_min, u_max, f_lo, 0))
    else:
        grid = sorted(
            {u_min, 0.0, u_max}
            | {u_min + 0.2 * k for k in range(int(((-2.0) - u_min) / 0.2) + 1)}
            | {-2.0 + 0.01 * k for k in range(350)}
            | {1.5 + 0.1 * k for k in range(int((u_max - 1.5) / 0.1) + 1)}
        )
        max_order = min(sign_changes - 1, 4)
        raw_roots = _find_xnpv_zeros(pts, grid, 0, max_order, norm_dec, u_min, u_max)

    r_roots = sorted(math.expm1(u) for u in raw_roots)
    roots: list[float] = []
    for r in r_roots:
        if not roots or abs(r - roots[-1]) > 1e-10 * max(1.0, abs(r)):
            roots.append(r)

    if not roots:
        return XirrResult(rate_pct=None, annualised=True, multi_root_warning=False)

    # Prefer the root closest to 12%
    best = min(roots, key=lambda r: abs(r - 0.12))
    pct = Decimal(str(round(best * 100.0, 1)))
    if proven_total is not None and pct.is_zero():
        # Float bisection can end on either side of zero. The exact total says which side the
        # root is on, so a gain or a round trip never shows as -0.0%.
        pct = pct.copy_sign(Decimal(-1 if proven_total < 0 else 1))
    return XirrResult(
        rate_pct=pct,
        annualised=True,
        multi_root_warning=(len(roots) > 1),
    )


@dataclass(frozen=True, slots=True)
class ReturnsLeftOut:
    """The instruments XIRR and TWR leave out, and why (issue #84). The one rule is `returns_left_out()`.

    `reasons` maps each instrument in the PAN and bucket scope to the reason codes for XIRR.
    `twr_reasons` maps the instruments TWR leaves out to their reasons: the disposal reasons plus
    `cost_unknown` when a no-known-cost arrival cannot be valued on its own date (decision 7).
    Left out means everything of the instrument: its current value, its cashflows and its value
    history, so a return never mixes a flow of one with the value of another.
    """

    reasons: Mapping[int, tuple[str, ...]]
    twr_reasons: Mapping[int, tuple[str, ...]] = field(default_factory=dict)

    @property
    def xirr_ids(self) -> frozenset[int]:
        return frozenset(self.reasons)

    @property
    def twr_ids(self) -> frozenset[int]:
        return frozenset(self.twr_reasons)

    def counted_ids(self, held_ids: Collection[int]) -> frozenset[int]:
        """The instruments to count and name: those still held, and any left out for a disposal
        or a split.

        An instrument no longer held that is left out only for an unknown cost or date was never
        counted, and still is not.
        """
        held = set(held_ids)
        return frozenset(
            i
            for i, codes in self.reasons.items()
            if i in held or i in self.twr_ids or UNRECORDED_US_SPLIT in codes
        )

    def reason_counts(self, ids: Collection[int]) -> tuple[tuple[str, int], ...]:
        """(reason code, instruments with it) for `ids`, in a fixed order; an instrument may have several."""
        out = []
        for code in RETURN_LEFT_OUT_LABELS:
            n = sum(1 for i in ids if code in self.reasons.get(i, ()))
            if n:
                out.append((code, n))
        return tuple(out)


def is_unvalued_transfer_out(ev: LedgerEvent) -> bool:
    """A transfer out with no amount: the units left, but what they were worth is not recorded.

    A fund merger's outgoing leg carries no amount by design and is not a disposal. An NPS
    scheme change or a charge that cancels units is also not an unvalued disposal.
    """
    if ev.event_type != "TRANSFER_OUT":
        return False
    from chavanni.core.nps import is_nps_internal_move

    if is_nps_internal_move(ev.detail):
        return False
    return ev.raw_amount == ZERO and not ev.detail.get("merger")


def _event_scope_reason_codes(
    ledger: Ledger,
    ev: LedgerEvent,
    *,
    cutoff: date,
    pan: str | None,
    instrument_ok,
    twr: bool,
) -> set[str]:
    if ev.trade_date > cutoff or not instrument_ok(ev.instrument_id):
        return set()
    acc = ledger.accounts.get(ev.account_id)
    if acc is None or acc.status == "superseded" or acc.superseded_by is not None:
        return set()
    if pan and acc.owner_pan != pan:
        return set()
    if statement_balance_adds_nothing(ev):
        return set()
    codes: set[str] = set()
    ev_fx_missing = getattr(ev, "fx_missing_date", None)
    if ev_fx_missing is not None:
        codes.add(FX_RATE_MISSING)
    if ev.event_type in ACQUISITION_EVENTS:
        facts = event_facts(ledger, ev)
        if twr:
            if ev.event_type in NO_MONEY_ARRIVAL_TYPES and facts.cost_known:
                # The balance of an EPF or PPF account is its value; it has no price.
                if ledger.instruments[ev.instrument_id].kind not in CASH_LEDGER_KINDS:
                    pt_on, fx_on = price_on_status(
                        ledger, ev.instrument_id, ev.trade_date, pan=pan, account_id=ev.account_id
                    )
                    if fx_on is not None:
                        codes.add(FX_RATE_MISSING)
                    elif pt_on is None:
                        pt_after, fx_after = price_after_status(
                            ledger,
                            ev.instrument_id,
                            ev.trade_date,
                            pan=pan,
                            account_id=ev.account_id,
                        )
                        if fx_after is not None:
                            codes.add(FX_RATE_MISSING)
                        elif pt_after is None:
                            codes.add(PRICE_MISSING)
            elif not facts.cost_known:
                pt_on, fx_on = price_on_status(
                    ledger, ev.instrument_id, ev.trade_date, pan=pan, account_id=ev.account_id
                )
                if fx_on is not None:
                    codes.add(FX_RATE_MISSING)
                elif pt_on is None and ev_fx_missing is None:
                    codes.add(COST_UNKNOWN)
        else:
            if ev_fx_missing is not None:
                if not facts.acquired_known:
                    codes.add(PURCHASE_DATE_UNKNOWN)
            else:
                codes.update(facts.reasons)
    elif is_market_sale(ev.event_type, ev.detail):
        codes.add(SALE_PRICE_UNKNOWN)
    elif is_unvalued_transfer_out(ev):
        codes.add(DISPOSAL_VALUE_UNKNOWN)
    if twr:
        codes &= TWR_LEFT_OUT_REASONS | {COST_UNKNOWN}
    return codes


@dataclass(frozen=True, slots=True)
class _InstrumentReplay:
    """One instrument's part of a replay, in the replay's order."""

    closed_matches: list[ClosedLotMatch] = field(default_factory=list)
    unmatched_disposals: list[UnmatchedDisposal] = field(default_factory=list)
    open_lots: list[OpenLot] = field(default_factory=list)
    cash_balances: list[tuple[tuple[int, int], CashBalanceState]] = field(default_factory=list)


def _replay_of_instrument(
    ledger: Ledger, replay: ReplayResult, instrument_id: int
) -> _InstrumentReplay:
    # The value holds the replay, so another replay can't get its id while this is kept.
    key = ("replay_by_instrument", id(replay))
    cached = ledger.memo.get(key)
    if cached is None or cached[0] is not replay:
        parts: dict[int, _InstrumentReplay] = defaultdict(_InstrumentReplay)
        for m in replay.closed_matches:
            parts[m.instrument_id].closed_matches.append(m)
        for ud in replay.unmatched_disposals:
            parts[ud.instrument_id].unmatched_disposals.append(ud)
        for lot in replay.open_lots:
            parts[lot.instrument_id].open_lots.append(lot)
        for cash_key, state in replay.cash_balances.items():
            parts[cash_key[1]].cash_balances.append((cash_key, state))
        cached = ledger.memo[key] = (replay, dict(parts))
    return cached[1].get(instrument_id) or _InstrumentReplay()


def _scope_rows(ledger: Ledger, only_instrument: int | None) -> list[LedgerEvent]:
    """The rows a scope can count. One holding reads only its own rows: Summary asks for each."""
    if only_instrument is None:
        return ledger.events
    return events_for_instrument(ledger, only_instrument)


@dataclass(frozen=True, slots=True)
class _InternalMoves:
    """Moves between instruments or accounts up to one day. The same for every counting scope."""

    events_by_id: Mapping[int, LedgerEvent]
    nps_groups: tuple[tuple[LedgerEvent, ...], ...]
    nps_event_ids: frozenset[int]
    own_event_ids: frozenset[int]
    merger_pairs: tuple[tuple[MatchedMove, LedgerEvent, LedgerEvent], ...]
    pair_event_ids: frozenset[int]


def _internal_moves(ledger: Ledger, cutoff: date, moves: tuple[MatchedMove, ...]) -> _InternalMoves:
    key = ("internal_moves", cutoff)
    cached = ledger.memo.get(key)
    if cached is not None and cached[0] == moves:
        return cached[1]
    events_by_id = {ev.id: ev for ev in ledger.events}
    nps_groups: dict[str, list[LedgerEvent]] = defaultdict(list)
    for ev in ledger.events:
        if ev.trade_date > cutoff:
            continue
        inst = ledger.instruments.get(ev.instrument_id)
        if inst is None or inst.kind != "nps":
            continue
        detail = ev.detail if isinstance(ev.detail, dict) else {}
        if detail.get("nps_scheme_change") and detail.get("change_id"):
            nps_groups[str(detail["change_id"])].append(ev)
    own_event_ids: set[int] = set()
    merger_pairs: list[tuple[MatchedMove, LedgerEvent, LedgerEvent]] = []
    for mv in moves:
        if not (mv.cost_known or getattr(mv, "fx_missing_only", False)):
            continue
        out_ev = events_by_id.get(mv.out_event_id)
        in_ev = events_by_id.get(mv.in_event_id)
        if out_ev is None or in_ev is None:
            continue
        if mv.kind == "own_transfer":
            own_event_ids.update((mv.out_event_id, mv.in_event_id))
        elif mv.kind == "fund_merger":
            merger_pairs.append((mv, out_ev, in_ev))
    result = _InternalMoves(
        events_by_id=events_by_id,
        nps_groups=tuple(tuple(group) for group in nps_groups.values()),
        nps_event_ids=frozenset(ev.id for group in nps_groups.values() for ev in group),
        own_event_ids=frozenset(own_event_ids),
        merger_pairs=tuple(merger_pairs),
        pair_event_ids=frozenset(
            eid for mv, _o, _i in merger_pairs for eid in (mv.out_event_id, mv.in_event_id)
        ),
    )
    ledger.memo[key] = (moves, result)
    return result


def _scope_return_reasons(
    ledger: Ledger,
    replay: ReplayResult,
    cutoff: date,
    *,
    pan: str | None,
    bucket: str | None,
    only_instrument: int | None,
    twr: bool,
) -> tuple[dict[int, frozenset[str]], frozenset[int]]:
    """Reasons and internal matched event ids for one counting scope.

    A merger pair is internal only when both funds are in the counted scope and neither has a
    reason of its own; otherwise the rows keep main's unknown-cost behaviour.
    """
    moves = _matched_moves_for(ledger, cutoff)
    shared = _internal_moves(ledger, cutoff, moves)
    events_by_id = shared.events_by_id
    own_event_ids = shared.own_event_ids
    pair_event_ids = shared.pair_event_ids
    merger_pairs = shared.merger_pairs
    rows = _scope_rows(ledger, only_instrument)
    scoped: ReplayResult | _InstrumentReplay = replay
    cash_balances = replay.cash_balances.items()
    if only_instrument is not None:
        # A merger between two other funds says nothing about this one.
        merger_pairs = tuple(
            pair
            for pair in merger_pairs
            if only_instrument in (pair[1].instrument_id, pair[2].instrument_id)
        )
        scoped = _replay_of_instrument(ledger, replay, only_instrument)
        cash_balances = scoped.cash_balances

    def instrument_ok(iid: int) -> bool:
        if only_instrument is not None:
            return iid == only_instrument
        inst = ledger.instruments.get(iid)
        return inst is not None and inst.matches_bucket(bucket)

    def account_ok(ev: LedgerEvent) -> bool:
        acc = ledger.accounts.get(ev.account_id)
        return (
            acc is not None
            and acc.status != "superseded"
            and acc.superseded_by is None
            and (not pan or acc.owner_pan == pan)
        )

    gift_match = family_gift_match(ledger, cutoff) if pan is None else None
    gift_inside: dict[int, Decimal] = {}
    if gift_match is not None:
        for eid, units in gift_match.inside_units.items():
            ev = events_by_id.get(eid)
            if (
                ev is not None
                and ev.trade_date <= cutoff
                and account_ok(ev)
                and instrument_ok(ev.instrument_id)
            ):
                gift_inside[eid] = units
    gift_full_ids = {
        eid
        for eid, units in gift_inside.items()
        if units >= abs(events_by_id[eid].quantity)
    }

    nps_partial_instruments: set[int] = set()
    nps_internal_ids: set[int] = set()
    for group in shared.nps_groups:
        group_ids = {ev.id for ev in group}
        complete_group = bool(group) and all(
            instrument_ok(ev.instrument_id) and account_ok(ev) and ev.trade_date <= cutoff
            for ev in group
        )
        # At a cutoff between debit and credit, the change is not yet complete.
        if not any(ev.event_type == "TRANSFER_OUT" for ev in group) or not any(
            ev.event_type == "TRANSFER_IN" for ev in group
        ):
            complete_group = False
        if complete_group:
            nps_internal_ids.update(group_ids)
        else:
            for ev in group:
                if instrument_ok(ev.instrument_id) and account_ok(ev):
                    nps_partial_instruments.add(ev.instrument_id)

    suppressed_share_credits = _suppressed_share_credit_ids(replay)
    uncertain_merged = _uncertain_merged_holdings(ledger, cutoff, moves, pan=pan)
    base: dict[int, set[str]] = defaultdict(set)
    if gift_match is not None:
        for iid in gift_match.ambiguous_instruments:
            if instrument_ok(iid):
                base[iid].add(GIFT_MATCH_AMBIGUOUS)
    if not twr:
        for iid in nps_partial_instruments:
            base[iid].add(NPS_SCHEME_CHANGE)
    # TWR judges a share with an unrecorded split by the values its period needs
    # (`twr_and_series`), not by the price of one row or of today. With no price from before any
    # split, those values would be cost, so the reasons stand.
    split_judged_later: dict[int, date] = {}
    if twr:
        for inst_id in unrecorded_split_instruments(ledger):
            for split_day in splits_over_held_units(ledger, inst_id, pan=pan):
                day_before = split_day - timedelta(days=1)
                if price_on_status(ledger, inst_id, day_before, pan=pan)[0] is not None:
                    split_judged_later[inst_id] = split_day
                    break
    for ev in rows:
        if (
            ev.id in own_event_ids
            or ev.id in pair_event_ids
            or ev.id in shared.nps_event_ids
            or ev.id in suppressed_share_credits
            or ev.id in gift_full_ids
        ):
            continue
        codes = _event_scope_reason_codes(
            ledger, ev, cutoff=cutoff, pan=pan, instrument_ok=instrument_ok, twr=twr
        )
        if ev.trade_date >= split_judged_later.get(ev.instrument_id, date.max):
            codes -= {COST_UNKNOWN, PRICE_MISSING}
        if codes:
            base[ev.instrument_id].update(codes)
    if not twr:
        for merged_id in uncertain_merged:
            if instrument_ok(merged_id):
                base[merged_id].add(CORPORATE_ACTION_SIDE)
    for m in scoped.closed_matches:
        if m.sale_price_known or m.sell_event_type not in ("MERGER",):
            continue
        acc = ledger.accounts.get(m.account_id)
        if (
            acc is None
            or acc.status == "superseded"
            or acc.superseded_by is not None
            or (pan and acc.owner_pan != pan)
            or not instrument_ok(m.instrument_id)
        ):
            continue
        base[m.instrument_id].add(SALE_PRICE_UNKNOWN)
    for ud in scoped.unmatched_disposals:
        acc = ledger.accounts.get(ud.account_id)
        if (
            acc is None
            or acc.status == "superseded"
            or acc.superseded_by is not None
            or (pan and acc.owner_pan != pan)
            or not instrument_ok(ud.instrument_id)
        ):
            continue
        base[ud.instrument_id].add(UNMATCHED_DISPOSAL)
    # Every held custom holding needs its own price: per account without an ISIN, per person
    # with one. So does each account of a share with an unrecorded split. Other instruments keep
    # one price per instrument.
    held_price_scopes: dict[tuple[int, str, object], tuple[int, str | None, int | None]] = {}
    for lot in scoped.open_lots:
        if lot.remaining_units <= HELD_UNITS_MIN:
            continue
        if pan and lot.owner_pan != pan:
            continue
        inst = ledger.instruments.get(lot.instrument_id)
        if inst is None or inst.kind in CASH_LEDGER_KINDS:
            continue
        if not instrument_ok(lot.instrument_id):
            continue
        acc = ledger.accounts.get(lot.account_id)
        if inst.kind == "custom" and inst.isin:
            owner = lot.owner_pan or (acc.owner_pan if acc is not None else None)
            skey = (lot.instrument_id, "pan", owner or f"account:{lot.account_id}")
            pan_arg, aid_arg = owner, lot.account_id
        elif priced_per_account(ledger, lot.instrument_id):
            skey = (lot.instrument_id, "account", lot.account_id)
            pan_arg, aid_arg = None, lot.account_id
        else:
            skey = (lot.instrument_id, "all", None)
            pan_arg, aid_arg = pan, None
        held_price_scopes.setdefault(
            skey, (lot.instrument_id, pan_arg, aid_arg)
        )
    for inst_id, pan_arg, aid_arg in held_price_scopes.values():
        pt, fx_missing = latest_price_status(
            ledger,
            inst_id,
            cutoff,
            max_step_back_days=None,
            pan=pan_arg,
            account_id=aid_arg,
        )
        if pt is None:
            if fx_missing is not None:
                base[inst_id].add(FX_RATE_MISSING)
            elif splits_over_held_units(
                ledger, inst_id, pan=pan_arg, account_id=aid_arg, on=cutoff
            ):
                base[inst_id].add(UNRECORDED_US_SPLIT)
            else:
                base[inst_id].add(PRICE_MISSING)
    # Units mixed by a split stay a reason even when none are left to price.
    for inst_id in unrecorded_split_instruments(ledger):
        if not instrument_ok(inst_id):
            continue
        for aid in accounts_straddling_splits(ledger, inst_id, cutoff):
            acc = ledger.accounts.get(aid)
            if (
                acc is not None
                and acc.status != "superseded"
                and acc.superseded_by is None
                and (not pan or acc.owner_pan == pan)
                and (inst_id, "account", aid) not in held_price_scopes
            ):
                base[inst_id].add(UNRECORDED_US_SPLIT)
    for inst_id in split_judged_later:
        if inst_id in base:
            base[inst_id].discard(UNRECORDED_US_SPLIT)
    # A provident fund (or fixed deposit) whose stated balance left money unplaced, or an open FD
    # that is past maturity or missing recent interest, has no reliable return.
    for (acc_id, inst_id), state in cash_balances:
        acc = ledger.accounts.get(acc_id)
        inst = ledger.instruments.get(inst_id)
        if acc is None or inst is None or inst.kind not in CASH_LEDGER_KINDS:
            continue
        if acc.status == "superseded" or acc.superseded_by is not None:
            continue
        if pan and acc.owner_pan != pan:
            continue
        if not instrument_ok(inst_id):
            continue
        if is_summary_deposit(inst.kind, inst.metadata):
            base[inst_id].add(FD_SNAPSHOT_ONLY)
        elif getattr(state, "returns_unknown", False):
            base[inst_id].add(
                PROVIDENT_INVESTED_UNKNOWN if inst.kind in ("epf", "ppf") else COST_UNKNOWN
            )
        if inst.kind == "fixed_deposit" and state.balance > ZERO:
            from chavanni.core.ledger.fixed_deposits import fd_balance_estimate_reason

            if fd_balance_estimate_reason(ledger, inst_id, pan=pan, as_of=cutoff) is not None:
                base[inst_id].add(FD_BALANCE_ESTIMATED)

    # Share mergers and demergers: neutral only when both instruments and accounts are counted.
    share_links: set[tuple[int, int]] = set()
    for eff in getattr(replay, "share_action_effects", ()) or ():
        acc = ledger.accounts.get(eff.account_id)
        if acc is None or acc.status == "superseded" or acc.superseded_by is not None:
            continue
        if pan and acc.owner_pan != pan:
            continue
        src_ok = instrument_ok(eff.source_instrument_id)
        new_ok = instrument_ok(eff.new_instrument_id)
        if only_instrument is not None:
            relevant = only_instrument in (eff.source_instrument_id, eff.new_instrument_id)
        else:
            relevant = src_ok or new_ok
        if not relevant:
            continue
        if not (src_ok and new_ok):
            if src_ok:
                base[eff.source_instrument_id].add(CORPORATE_ACTION_SIDE)
            if new_ok:
                base[eff.new_instrument_id].add(CORPORATE_ACTION_SIDE)
        else:
            share_links.add((eff.source_instrument_id, eff.new_instrument_id))
    # A reason on either side of a share merger/demerger leaves both sides out: counting only one
    # side would mix the old purchase with the new value or drop the cost of the new value. A
    # company that received no shares and has no rows of its own is not a holding to list.
    event_instruments = (
        {ev.instrument_id for ev in ledger.events if ev.trade_date <= cutoff}
        if share_links
        else set()
    )
    held_instrument_ids = {key[0] for key in held_price_scopes}

    def _side_exists(iid: int) -> bool:
        return iid in held_instrument_ids or iid in event_instruments

    while True:
        changed_share = False
        for src_iid, new_iid in share_links:
            combined = set(base.get(src_iid, ())) | set(base.get(new_iid, ()))
            if not combined:
                continue
            if _side_exists(src_iid) and not combined <= base.get(src_iid, set()):
                base[src_iid].update(combined)
                changed_share = True
            if _side_exists(new_iid) and not combined <= base.get(new_iid, set()):
                base[new_iid].update(combined)
                changed_share = True
        if not changed_share:
            break

    pair_contrib: dict[int, dict[int, set[str]]] = {}
    pair_counted: dict[int, bool] = {}
    for mv, out_ev, in_ev in merger_pairs:
        contrib: dict[int, set[str]] = defaultdict(set)
        for ev in (out_ev, in_ev):
            codes = _event_scope_reason_codes(
                ledger, ev, cutoff=cutoff, pan=pan, instrument_ok=instrument_ok, twr=twr
            )
            if codes:
                contrib[ev.instrument_id].update(codes)
        pair_contrib[mv.out_event_id] = dict(contrib)
        pair_counted[mv.out_event_id] = (
            instrument_ok(mv.out_instrument_id)
            and instrument_ok(mv.in_instrument_id)
            and account_ok(out_ev)
            and account_ok(in_ev)
        )

    # An outgoing merger row that isn't internal would turn the old fund into a cash withdrawal (or
    # lose it) when its purchase is counted, so XIRR leaves the old fund out with a reason.
    always_internal = (
        set(own_event_ids) | set(suppressed_share_credits) | nps_internal_ids | gift_full_ids
    )
    merger_outs: dict[int, int] = {}
    if not twr:
        from chavanni.core.ledger.moves import _is_merger_out

        counted_rows = [
            ev
            for ev in rows
            if ev.trade_date <= cutoff and account_ok(ev) and instrument_ok(ev.instrument_id)
        ]
        bought = {
            ev.instrument_id
            for ev in counted_rows
            if ev.event_type in INFLOW_TYPES and not statement_balance_adds_nothing(ev)
        }
        merger_outs = {
            ev.id: ev.instrument_id
            for ev in counted_rows
            if ev.instrument_id in bought
            and ev.id not in always_internal
            and _is_merger_out(ev, ledger)
        }

    def left_out_with(internal: set[int]) -> dict[int, set[str]]:
        total: dict[int, set[str]] = {i: set(codes) for i, codes in base.items()}
        for out_id, contrib in pair_contrib.items():
            if out_id not in internal:
                for iid, codes in contrib.items():
                    total.setdefault(iid, set()).update(codes)
        for out_id, iid in merger_outs.items():
            if out_id not in internal:
                total.setdefault(iid, set()).add(CORPORATE_ACTION_SIDE)
        return total

    # Leaving one fund out takes the mergers into and out of it with it, along a whole chain.
    internal: set[int] = {out_id for out_id, counted in pair_counted.items() if counted}
    while True:
        total = left_out_with(internal)
        drop = {
            mv.out_event_id
            for mv, _oev, _iev in merger_pairs
            if mv.out_event_id in internal
            and (total.get(mv.out_instrument_id) or total.get(mv.in_instrument_id))
        }
        if not drop:
            break
        internal -= drop
    internal_ids = set(always_internal)
    for mv, _oev, _iev in merger_pairs:
        if mv.out_event_id in internal:
            internal_ids.update((mv.out_event_id, mv.in_event_id))
    reasons = {
        iid: frozenset(codes)
        for iid, codes in total.items()
        if codes and instrument_ok(iid)
    }
    return reasons, frozenset(internal_ids)


def returns_left_out(
    ledger: Ledger,
    replay: ReplayResult | None = None,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    instrument_id: int | None = None,
) -> ReturnsLeftOut:
    """Which instruments XIRR and TWR leave out for a PAN/bucket (or one instrument) scope."""
    rep = replay or _replay_for(ledger)
    xirr_reasons, _xirr_internal = _scope_return_reasons(
        ledger,
        rep,
        ledger.as_of,
        pan=pan,
        bucket=bucket,
        only_instrument=instrument_id,
        twr=False,
    )
    twr_reasons, _twr_internal = _scope_return_reasons(
        ledger,
        rep,
        ledger.as_of,
        pan=pan,
        bucket=bucket,
        only_instrument=instrument_id,
        twr=True,
    )
    order = list(RETURN_LEFT_OUT_LABELS)
    scoped = {
        i: tuple(sorted(codes, key=order.index))
        for i, codes in sorted(xirr_reasons.items())
    }
    twr_scoped = {
        i: tuple(sorted(codes, key=order.index))
        for i, codes in sorted(twr_reasons.items())
        if codes
    }
    return ReturnsLeftOut(reasons=scoped, twr_reasons=twr_scoped)


def internal_return_event_ids(
    ledger: Ledger,
    cutoff: date | None = None,
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> frozenset[int]:
    """Event ids XIRR treats as internal (matched own transfers, fund mergers, NPS moves)."""
    cut = cutoff or ledger.as_of
    rep = _replay_for(ledger, cut)
    _reasons, internal = _scope_return_reasons(
        ledger, rep, cut, pan=pan, bucket=bucket, only_instrument=None, twr=False
    )
    return internal


def _units_with_counted_money(
    ledger: Ledger, cutoff: date
) -> tuple[dict[int, Decimal], dict[int, set[int]]]:
    """For each row that takes units out: units whose money counts as put in, and their rows."""
    units: dict[int, Decimal] = defaultdict(lambda: ZERO)
    sources: dict[int, set[int]] = defaultdict(set)
    for match in _replay_for(ledger, cutoff).closed_matches:
        if match.cost_known and match.acquired_known:
            units[match.sell_event_id] += match.units
            sources[match.sell_event_id].add(
                match.lot_id if match.origin_event_id is None else match.origin_event_id
            )
    return units, sources


def family_gift_match(ledger: Ledger, cutoff: date) -> FamilyGiftMatch:
    """The one family gift rule of XIRR, TWR, Monthly Cashflows and the benchmark.

    See `family_gifts.py` for the rule itself.
    """
    key = ("family_gift_match", cutoff)
    cached = ledger.memo.get(key)
    if isinstance(cached, FamilyGiftMatch):
        return cached
    # Purchases of one person that arrived on one day are sold in an order that depends on how the
    # rows were entered, so each of them counts for a row that took any of that day's units.
    rep = _replay_for(ledger, cutoff)
    day_of = {ev.id: ev.trade_date for ev in ledger.events}

    def arrival(lot: ClosedLotMatch | OpenLot) -> tuple[object, ...]:
        source = lot.lot_id if lot.origin_event_id is None else lot.origin_event_id
        acc = ledger.accounts.get(lot.account_id)
        person = acc.owner_pan if acc is not None else None
        return (lot.instrument_id, person or lot.account_id, day_of.get(source, lot.acq_date))

    arrived: dict[tuple[object, ...], set[date]] = defaultdict(set)
    for lot in (*rep.closed_matches, *rep.open_lots):
        if lot.acquired_known:
            arrived[arrival(lot)].add(lot.acq_date)
    bought_on: dict[int, set[date]] = defaultdict(set)
    for closed in rep.closed_matches:
        bought_on[closed.sell_event_id] |= arrived.get(arrival(closed), set())
    match = match_family_gifts(
        ledger,
        cutoff,
        own_moves=frozenset(
            eid
            for mv in _matched_moves_for(ledger, cutoff)
            for eid in (mv.out_event_id, mv.in_event_id)
        ),
        bought_on={eid: frozenset(days) for eid, days in bought_on.items()},
    )
    ledger.memo[key] = match
    return match


def _gift_outside_amount(amount: Decimal, inside_units: Decimal, quantity: Decimal) -> Decimal:
    """The part of `amount` for units outside the family, exact to the paisa.

    The inside part is rounded half-up to paisa; the outside part is the remainder, so
    inside + outside always equals the original amount.
    """
    if amount <= ZERO or inside_units <= ZERO or quantity <= ZERO:
        return amount if amount > ZERO else ZERO
    if inside_units >= quantity:
        return ZERO
    inside = (amount * inside_units / quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if inside > amount:
        inside = amount
    return amount - inside


def gift_cashflow_outside(amount: Decimal, ev: LedgerEvent, inside_units: Decimal) -> Decimal:
    """Cashflow magnitude left after leaving out the part of a row whose units stay in family."""
    return _gift_outside_amount(amount, inside_units, abs(ev.quantity))


def own_moves_with_uncounted_money(ledger: Ledger, cutoff: date) -> frozenset[int]:
    """Rows of own transfers and fund mergers whose first purchase doesn't count as money put in.

    Units bought without a date are not money put in. When the person enters the cost and date on
    the row that arrived, that row is the only one that shows the money.
    """
    moves = _matched_moves_for(ledger, cutoff)
    if not moves:
        return frozenset()
    units, _sources = _units_with_counted_money(ledger, cutoff)
    quantities = {ev.id: abs(ev.quantity) for ev in ledger.events}
    return frozenset(
        eid
        for mv in moves
        if units[mv.out_event_id] < quantities.get(mv.out_event_id, ZERO)
        for eid in (mv.out_event_id, mv.in_event_id)
    )


def dividend_cash_received(ev: LedgerEvent) -> Decimal:
    """Cash received for an outflow/dividend event: gross minus fees and foreign tax withheld."""
    base = ev.amount - ev.fees
    if ev.event_type == "DIVIDEND" and isinstance(ev.detail, dict):
        raw_w = ev.detail.get("foreign_tax_withheld")
        if raw_w not in (None, ""):
            try:
                withheld = Decimal(str(raw_w))
                if withheld > ZERO:
                    base -= withheld
            except (DecimalException, ValueError, TypeError):
                pass
    return max(ZERO, base)


def portfolio_cashflows(
    ledger: Ledger,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    instrument_id: int | None = None,
    current_value: Decimal | None = None,
    exclude_instruments: frozenset[int] | set[int] = frozenset(),
) -> list[tuple[date, Decimal]]:
    """Extract investor cashflows (negative = invested, positive = withdrawn/terminal).

    `exclude_instruments` leaves out every flow of those instruments (for example ones with an
    unknown cost); `current_value` must then exclude their value too.
    """
    if instrument_id is None:
        require_rupee_ledger(ledger, "portfolio_cashflows")
    cutoff = ledger.as_of
    cfs: list[tuple[date, Decimal]] = []

    source = ledger.events if instrument_id is None else events_for_instrument(ledger, instrument_id)
    rep_for_credits = _replay_for(ledger, cutoff)
    suppressed_credits = _suppressed_share_credit_ids(rep_for_credits)
    gift_match = family_gift_match(ledger, cutoff) if pan is None else None
    gift_inside = gift_match.inside_units if gift_match is not None else {}
    gift_unclear = gift_match.unclear_event_ids if gift_match is not None else frozenset()
    if instrument_id is not None:
        internal_known = {
            eid
            for mv in _matched_moves_for(ledger, cutoff)
            if mv.cost_known and mv.kind == "own_transfer"
            for eid in (mv.out_event_id, mv.in_event_id)
        }
        internal_known.update(suppressed_credits)
    else:
        rep = rep_for_credits
        _reasons, internal_set = _scope_return_reasons(
            ledger,
            rep,
            cutoff,
            pan=pan,
            bucket=bucket,
            only_instrument=None,
            twr=False,
        )
        internal_known = set(internal_set)
    for ev in source:
        if ev.trade_date > cutoff or ev.id in internal_known:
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
        if statement_balance_adds_nothing(ev):
            continue

        from chavanni.core.nps import is_nps_internal_move

        if is_nps_internal_move(ev.detail):
            continue
        if ev.id in gift_unclear:
            continue
        inside = gift_inside.get(ev.id, ZERO)
        if inside > ZERO and inside >= abs(ev.quantity):
            continue
        # Dividend reinvestments and mergers are internal, not external cashflows
        if ev.event_type in INFLOW_TYPES:
            # Money went in on the purchase date, which a user may have entered for an opening balance.
            gross = ev.amount + ev.fees
            outside = (
                gift_cashflow_outside(gross, ev, inside) if inside > ZERO else gross
            )
            if outside > ZERO:
                cfs.append((acquisition_date(ev), -outside))
        elif ev.event_type in OUTFLOW_TYPES:
            gross = dividend_cash_received(ev)
            outside = (
                gift_cashflow_outside(gross, ev, inside) if inside > ZERO else gross
            )
            if outside > ZERO:
                cfs.append((ev.trade_date, outside))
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
    left = returns_left_out(ledger, pan=pan, instrument_id=instrument_id).reasons.get(
        instrument_id, ()
    )
    # `price_missing` does not hide a caller-supplied current value; every other left-out reason
    # means the instrument must not show a return. An empty result then keeps its reason.
    if any(code != PRICE_MISSING for code in left):
        return XirrResult(rate_pct=None, annualised=True)
    cfs = portfolio_cashflows(
        ledger,
        pan=pan,
        instrument_id=instrument_id,
        current_value=current_value,
    )
    return xirr(cfs)


def _inflow_value(ledger: Ledger, ev: LedgerEvent, *, pan: str | None = None) -> Decimal:
    """Value an inflow brought into the portfolio, for TWR.

    For units whose cost is unknown (a zero-cost transfer, an opening balance) the stored amount is
    not what they were worth, so use their market value on the day when a price exists (decision 7;
    an arrival that cannot be valued is left out of TWR in returns_left_out). A statement arrival
    whose entered purchase date is earlier than the row's own date (an opening balance or transfer
    credit) is also valued at market on the day it arrives, not at the old cost, which would
    create a made-up gain when the cost is entered (#164).
    """
    no_money_arrival = (
        ev.event_type in NO_MONEY_ARRIVAL_TYPES
        and ledger.instruments[ev.instrument_id].kind not in CASH_LEDGER_KINDS
    )
    if no_money_arrival or not event_facts(ledger, ev).cost_known:
        pt, fx_missing = price_on_status(
            ledger, ev.instrument_id, ev.trade_date, pan=pan, account_id=ev.account_id
        )
        if fx_missing is not None:
            return ZERO
        if pt is None:
            pt = price_after(
                ledger, ev.instrument_id, ev.trade_date, pan=pan, account_id=ev.account_id
            )
        if pt is not None:
            return (abs(ev.quantity) - units_added_by_split(ledger, ev)) * pt.price
        if no_money_arrival:
            return ZERO
    return ev.amount + ev.fees


def _matched_move_market_value(ledger: Ledger, ev: LedgerEvent, *, pan: str | None = None) -> Decimal:
    """Market value of one leg of a matched move on its own date, for TWR."""
    pt, fx_missing = price_on_status(
        ledger, ev.instrument_id, ev.trade_date, pan=pan, account_id=ev.account_id
    )
    if fx_missing is not None:
        return ZERO
    if pt is None and ev.detail.get("nps_scheme_change"):
        # Use the same first available NAV as the chart's value on the credit date.
        pt = price_after(
            ledger, ev.instrument_id, ev.trade_date, pan=pan, account_id=ev.account_id
        )
    units = abs(ev.quantity)
    if pt is not None:
        return units * pt.price
    if ev.detail.get("nps_scheme_change"):
        if ev.detail.get("change_amount") is not None:
            try:
                change_amount = Decimal(str(ev.detail["change_amount"]))
            except (DecimalException, ValueError):
                change_amount = ZERO
            if change_amount > ZERO:
                return change_amount
        if ev.event_type == "TRANSFER_OUT" and units > ZERO:
            prior_day = ev.trade_date - timedelta(days=1)
            cps = replay_checkpoints(ledger, [prior_day])
            series = cps.get((ev.account_id, ev.instrument_id))
            if series:
                prior_units, prior_cost = series[0][:2]
                if prior_units > ZERO and prior_cost > ZERO:
                    return prior_cost * min(Decimal("1"), units / prior_units)
    if ev.event_type in INFLOW_TYPES:
        return ev.amount + ev.fees
    return max(ZERO, ev.amount - ev.fees)


# Kinds valued with a price per unit, and how far from its date one may be in a past value.
_DATED_PRICE_KINDS = frozenset({"equity", "etf", "sgb", "mutual_fund", "nps", "custom"})
_OLD_PRICE_DAYS = 15


def _portfolio_values_on_dates(
    ledger: Ledger,
    dates: list[date],
    *,
    pan: str | None = None,
    bucket: str | None = None,
    exclude_instruments: Collection[int] = (),
    price_needed_on: Collection[date] = (),
    old_price_ids: set[int] | None = None,
    next_day_price_on: Collection[date] = (),
    fx_missing_by_date: dict[int, set[int]] | None = None,
    split_unsafe: dict[int, set[int]] | None = None,
    split_missing_by_date: dict[int, set[int]] | None = None,
) -> list[tuple[Decimal, Decimal]]:
    """Return (market_value, net_invested) for each sorted unique date using ONE replay pass.

    `exclude_instruments` leaves out the whole history of those instruments, as `portfolio_cashflows`
    does for their flows. Valuation uses one shared `price_on()` for stored and trade prices.
    `old_price_ids` collects the instruments that had no price near a date in `price_needed_on`.
    On a date in `next_day_price_on`, an instrument with only an old price takes the next day's.
    When an instrument's FX rate is missing on a date, `fx_missing_by_date[i]` records that
    instrument and never falls back to a later price or to cost. Nor does it when a split-date
    conflict withholds the price: `split_unsafe[i]` records the instrument.
    Likewise where an unrecorded split leaves units that no price fits, even none counted any more:
    `split_missing_by_date[i]` records the instrument.
    """
    require_rupee_ledger(ledger, "_portfolio_values_on_dates")
    if not dates:
        return []
    cps = replay_checkpoints(ledger, dates)

    scoped: list[tuple[int, int, list]] = []
    for (acc_id, inst_id), series in cps.items():
        acc = ledger.accounts.get(acc_id)
        if acc is None or (pan and acc.owner_pan != pan):
            continue
        inst = ledger.instruments[inst_id]
        if inst_id in exclude_instruments or not inst.matches_bucket(bucket):
            continue
        scoped.append((acc_id, inst_id, series))

    out: list[tuple[Decimal, Decimal]] = []
    for i, d in enumerate(dates):
        total_val = ZERO
        total_cost = ZERO
        px_cache: dict[tuple[int, int], tuple[Decimal | None, bool]] = {}
        for acc_id, inst_id, series in scoped:
            units, cost, cash_val, known_cost, pending_units = series[i]
            if cash_val is not None:
                total_val += cash_val
                total_cost += cost
                continue
            valued_units = units + pending_units
            if valued_units <= ZERO:
                if acc_id in accounts_straddling_splits(ledger, inst_id, d):
                    if split_missing_by_date is not None:
                        split_missing_by_date.setdefault(i, set()).add(inst_id)
                continue
            # "Invested" counts only lots whose cost is known; an unknown cost is not money in.
            total_cost += known_cost
            cache_key = (inst_id, acc_id)
            if cache_key not in px_cache:
                if d == ledger.as_of and splits_over_held_units(ledger, inst_id, pan=pan):
                    # Today's value is the one Holdings shows, which takes no price from a trade.
                    pt, fx_missing = latest_price_status(
                        ledger, inst_id, d, max_step_back_days=None, pan=pan, account_id=acc_id
                    )
                else:
                    pt, fx_missing = price_on_status(
                        ledger, inst_id, d, pan=pan, account_id=acc_id
                    )
                if (
                    pt is None
                    and fx_missing is None
                    and latest_close_withheld_for_split(ledger, inst_id, d)
                ):
                    if split_unsafe is not None:
                        split_unsafe.setdefault(i, set()).add(inst_id)
                    continue
                if fx_missing is not None:
                    # Never fall back to a later price or to cost when the FX rate is missing.
                    px_cache[cache_key] = (None, True)
                else:
                    if pt is None:
                        pt_after, fx_after = price_after_status(
                            ledger, inst_id, d, pan=pan, account_id=acc_id
                        )
                        if fx_after is not None:
                            px_cache[cache_key] = (None, True)
                            pt = None
                        else:
                            pt = pt_after
                            splits = splits_over_held_units(ledger, inst_id, pan=pan)
                            if pt is None and splits and splits[0] <= d:
                                # What was paid is no value for units that a split recounts.
                                if split_missing_by_date is not None:
                                    split_missing_by_date.setdefault(i, set()).add(inst_id)
                                continue
                    if cache_key not in px_cache:
                        is_old = pt is None or abs((d - pt.as_of).days) > _OLD_PRICE_DAYS
                        # Before the next day's price stands in, which would make an old one look recent.
                        if (
                            is_old
                            and old_price_ids is not None
                            and d in price_needed_on
                            and ledger.instruments[inst_id].kind in _DATED_PRICE_KINDS
                        ):
                            old_price_ids.add(inst_id)
                        if is_old and d in next_day_price_on:
                            next_day = d + timedelta(days=1)
                            next_pt, next_fx = price_on_status(
                                ledger, inst_id, next_day, pan=pan, account_id=acc_id
                            )
                            # A price from after a split or bonus is not for the units held today.
                            if (
                                next_fx is None
                                and next_pt is not None
                                and next_pt.as_of == next_day
                                and not any(
                                    ca.ex_date == next_day
                                    for ca in ledger.corporate_actions.get(inst_id, [])
                                )
                            ):
                                pt = next_pt
                        px_cache[cache_key] = (pt.price if pt is not None else None, False)
            px, is_fx_missing = px_cache[cache_key]
            if is_fx_missing:
                if fx_missing_by_date is not None:
                    fx_missing_by_date.setdefault(i, set()).add(inst_id)
                continue
            total_val += valued_units * px if px is not None else cost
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
        if span_days <= 0 or factor < ZERO:
            return None
        if factor == ZERO:
            return Decimal("-100.0")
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


@dataclass(slots=True)
class _Fill:
    """One purchase or sale, for cash. `units` is what a day trade can match; rupees in a cash ledger."""

    order: tuple[object, ...]
    units: Decimal
    cash: Decimal


@dataclass(slots=True)
class _HoldingDayCash:
    """What one holding took in and paid out in cash on one day."""

    bought: list[_Fill] = field(default_factory=list)
    sold: list[_Fill] = field(default_factory=list)
    income: Decimal = ZERO

    def cash_in_and_out(self) -> tuple[Decimal, Decimal]:
        """Cash in and out, leaving out the units both bought and sold that day."""
        both = min(sum((f.units for f in side), ZERO) for side in (self.bought, self.sold))
        return (
            _cash_after_first_units(self.bought, both),
            _cash_after_first_units(self.sold, both) + self.income,
        )


def _cash_after_first_units(fills: Collection[_Fill], units: Decimal) -> Decimal:
    """Cash of the fills left once the earliest `units` are taken out, as intraday matching does."""
    cash = ZERO
    for fill in sorted(fills, key=lambda f: f.order):
        taken = min(units, fill.units)
        units -= taken
        cash += fill.cash * (fill.units - taken) / fill.units if taken > ZERO else fill.cash
    return cash


def _cash_switched(holdings: Collection[_HoldingDayCash]) -> Decimal:
    """Cash one holding paid out that another took in the same day: it only moved.

    A day trade is not a switch. The money it used was at work that day, and its profit or loss is
    not money moved, so its units are left out on both sides.
    """
    flows = [h.cash_in_and_out() for h in holdings]
    return min(sum((i for i, _o in flows), ZERO), sum((o for _i, o in flows), ZERO))


def twr_and_series(
    ledger: Ledger,
    start: date,
    end: date,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    max_points: int | None = None,
    replay: ReplayResult | None = None,
) -> TwrSeries:
    """Compute chain-linked TWR across cashflow boundaries and compare against Nifty 50.

    `max_points` only thins the returned chart series; the headline TWR always uses every
    cashflow boundary.

    Instruments in `returns_left_out(...).twr_ids` (issue #84) are left out of the return: their
    flows, their value on every date and their first event date. The chart's value and invested
    columns still show the whole portfolio, since they are amounts and not a return.
    """
    require_rupee_ledger(ledger, "twr_and_series")
    twr_left_out = returns_left_out(ledger, replay, pan=pan, bucket=bucket).twr_ids
    return _twr_and_series_impl(
        ledger,
        start,
        end,
        pan=pan,
        bucket=bucket,
        max_points=max_points,
        replay=replay,
        twr_left_out=twr_left_out,
    )


def _twr_and_series_impl(
    ledger: Ledger,
    start: date,
    end: date,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    max_points: int | None = None,
    replay: ReplayResult | None = None,
    twr_left_out: frozenset[int] = frozenset(),
    _fx_excluded_dates: Mapping[int, date] = (),
    _split_excluded: frozenset[int] = frozenset(),
    _split_date: frozenset[int] = frozenset(),
    _also_sample: Collection[date] = (),
) -> TwrSeries:
    fx_excl_map: dict[int, date] = dict(_fx_excluded_dates) if _fx_excluded_dates else {}
    fx_excl_ids = frozenset(fx_excl_map)
    twr_rep = replay or _replay_for(ledger, end)
    _twr_reasons, twr_internal = _scope_return_reasons(
        ledger,
        twr_rep,
        end,
        pan=pan,
        bucket=bucket,
        only_instrument=None,
        twr=True,
    )
    known_move_by_event = {}
    moves = _matched_moves_for(ledger, end)
    for mv in moves:
        if (
            mv.cost_known
            and mv.out_event_id in twr_internal
            and mv.in_event_id in twr_internal
        ):
            known_move_by_event[mv.out_event_id] = mv
            known_move_by_event[mv.in_event_id] = mv
    shared_moves = _internal_moves(ledger, end, moves)
    # An NPS scheme change is self-cancelling in TWR only when every leg is counted on
    # the same day. Otherwise (cross-day gap, cutoff before credit, or a leg left out of
    # TWR), net each group's counted legs per day at market value.
    nps_group_by_event: dict[int, int] = {}
    nps_gap_ids: set[int] = set()
    for group_idx, group in enumerate(shared_moves.nps_groups):
        same_day_counted = (
            len({row.trade_date for row in group}) == 1
            and all(
                row.id in twr_internal and row.instrument_id not in twr_left_out
                for row in group
            )
        )
        for row in group:
            nps_group_by_event[row.id] = group_idx
            if not same_day_counted:
                nps_gap_ids.add(row.id)
    # Legacy NPS scheme changes without change_id: pair unambiguous same-day rows by
    # (account_id, trade_date, src_id, dst_id) so fully counted pairs stay flow-free.
    legacy_nps_groups: dict[tuple[int, date, int, int], list[LedgerEvent]] = defaultdict(list)
    for ev in ledger.events:
        if ev.trade_date > end or ev.id in nps_group_by_event:
            continue
        inst = ledger.instruments.get(ev.instrument_id)
        if inst is None or inst.kind != "nps":
            continue
        detail = ev.detail if isinstance(ev.detail, dict) else {}
        if not detail.get("nps_scheme_change") or detail.get("nps_charge"):
            continue
        if ev.event_type == "TRANSFER_OUT":
            src_id, dst_id = ev.instrument_id, detail.get("to_instrument_id")
        elif ev.event_type == "TRANSFER_IN":
            src_id, dst_id = detail.get("from_instrument_id"), ev.instrument_id
        else:
            continue
        if isinstance(src_id, int) and isinstance(dst_id, int):
            legacy_nps_groups[(ev.account_id, ev.trade_date, src_id, dst_id)].append(ev)

    def _row_counted_in_twr(row: LedgerEvent) -> bool:
        acc = ledger.accounts.get(row.account_id)
        inst = ledger.instruments.get(row.instrument_id)
        return (
            acc is not None
            and acc.status != "superseded"
            and acc.superseded_by is None
            and (not pan or acc.owner_pan == pan)
            and inst is not None
            and inst.matches_bucket(bucket)
            and row.instrument_id not in twr_left_out
        )

    next_group_idx = len(shared_moves.nps_groups)
    for group in legacy_nps_groups.values():
        same_day_counted = (
            any(row.event_type == "TRANSFER_OUT" for row in group)
            and any(row.event_type == "TRANSFER_IN" for row in group)
            and all(_row_counted_in_twr(row) for row in group)
        )
        for row in group:
            nps_group_by_event[row.id] = next_group_idx
            if not same_day_counted:
                nps_gap_ids.add(row.id)
        next_group_idx += 1
    suppressed_share_credits = _suppressed_share_credit_ids(twr_rep)
    gift_match = family_gift_match(ledger, end) if pan is None else None
    gift_inside = gift_match.inside_units if gift_match is not None else {}
    gift_unclear = gift_match.unclear_event_ids if gift_match is not None else frozenset()
    # Group external cashflows by date. Inside gift units move between dates at market value;
    # aggregating them by date lets a same-day pair cancel exactly and links different days.
    inflows: dict[date, Decimal] = defaultdict(Decimal)
    outflows: dict[date, Decimal] = defaultdict(Decimal)
    nps_group_day_flow: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
    day_cash: dict[date, dict[tuple[int, int], _HoldingDayCash]] = defaultdict(
        lambda: defaultdict(_HoldingDayCash)
    )

    def add_flow(day: date, amount: Decimal) -> None:
        if amount < ZERO:
            outflows[day] -= amount
        else:
            inflows[day] += amount

    def cash_fill(ev: LedgerEvent, cash: Decimal) -> _Fill:
        inst = ledger.instruments[ev.instrument_id]
        if inst.effective_kind == "mutual_fund":
            units = ZERO  # A fund can't be day traded: redeeming and buying back is a switch.
        else:
            units = cash if inst.kind in CASH_LEDGER_KINDS else abs(ev.quantity)
        return _Fill(
            order=event_source_natural_key(ev, ledger.accounts.get(ev.account_id)),
            units=units,
            cash=cash,
        )

    # Interest added to an EPF, PPF or FD balance arrives on one day but was earned before it.
    balance_interest: list[LedgerEvent] = []
    first_date_by_holding: dict[tuple[int, int], date] = {}
    inside_net_units: dict[tuple[date, int], Decimal] = defaultdict(Decimal)
    inside_fallback: dict[tuple[date, int], Decimal] = defaultdict(Decimal)
    first_event_date: date | None = None
    first_any_date: date | None = None  # including instruments left out, for the amounts on the chart
    for ev in ledger.events:
        if ev.trade_date > end or ev.id in suppressed_share_credits:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.status == "superseded":
            continue
        if pan and acc.owner_pan != pan:
            continue
        inst = ledger.instruments[ev.instrument_id]
        if not inst.matches_bucket(bucket):
            continue
        if statement_balance_adds_nothing(ev):
            continue
        if first_any_date is None or ev.trade_date < first_any_date:
            first_any_date = ev.trade_date
        if ev.instrument_id in twr_left_out:
            continue
        from chavanni.core.nps import is_nps_charge, is_nps_internal_move

        if is_nps_internal_move(ev.detail):
            if not is_nps_charge(ev.detail):
                if first_event_date is None or ev.trade_date < first_event_date:
                    first_event_date = ev.trade_date
                group_idx = nps_group_by_event.get(ev.id)
                if group_idx is None:
                    value = _matched_move_market_value(ledger, ev, pan=pan)
                    if value != ZERO:
                        add_flow(ev.trade_date, value if ev.event_type == "TRANSFER_IN" else -value)
                elif ev.id in nps_gap_ids:
                    value = _matched_move_market_value(ledger, ev, pan=pan)
                    signed = value if ev.event_type == "TRANSFER_IN" else -value
                    nps_group_day_flow[(group_idx, ev.trade_date)] += signed
            continue
        if first_event_date is None or ev.trade_date < first_event_date:
            first_event_date = ev.trade_date
        holding = (ev.account_id, ev.instrument_id)
        first_date_by_holding[holding] = min(
            ev.trade_date, first_date_by_holding.get(holding, ev.trade_date)
        )
        if ev.id in gift_unclear:
            continue
        move = known_move_by_event.get(ev.id)
        if move is not None:
            # A matched move with known cost is not outside money. Same-day legs add no flow;
            # different-day legs value both legs at market price so TWR stays linked.
            if move.out_date != move.in_date:
                value = _matched_move_market_value(ledger, ev, pan=pan)
                if ev.id == move.out_event_id:
                    add_flow(ev.trade_date, -value)
                else:
                    add_flow(ev.trade_date, value)
            continue
        if _merger_out_event(ev) and inst.effective_kind == "mutual_fund":
            # An outgoing merger row is internal only when its credit is internal too (handled
            # above); otherwise it is money out at market value that day, not at a zero amount.
            pt = price_on(
                ledger, ev.instrument_id, ev.trade_date, pan=pan, account_id=ev.account_id
            )
            value = abs(ev.quantity) * pt.price if pt is not None else max(ZERO, ev.amount - ev.fees)
            add_flow(ev.trade_date, -value)
            continue
        inside = gift_inside.get(ev.id, ZERO)
        if ev.event_type in INFLOW_TYPES:
            base_value = _inflow_value(ledger, ev, pan=pan)
            outside = (
                gift_cashflow_outside(base_value, ev, inside) if inside > ZERO else base_value
            )
            if inside > ZERO:
                inside_part = base_value - outside
                key_day = (ev.trade_date, ev.instrument_id)
                inside_net_units[key_day] += inside
                inside_fallback[key_day] += inside_part
            add_flow(ev.trade_date, outside)
            if ev.event_type not in _CASHLESS_FLOW_TYPES:
                day_cash[ev.trade_date][holding].bought.append(cash_fill(ev, outside))
        elif ev.event_type in OUTFLOW_TYPES:
            base_value = dividend_cash_received(ev)
            outside = (
                gift_cashflow_outside(base_value, ev, inside) if inside > ZERO else base_value
            )
            if inside > ZERO:
                inside_part = base_value - outside
                key_day = (ev.trade_date, ev.instrument_id)
                inside_net_units[key_day] -= inside
                inside_fallback[key_day] -= inside_part
            add_flow(ev.trade_date, -outside)
            if ev.event_type == "DIVIDEND":
                day_cash[ev.trade_date][holding].income += outside
            elif ev.event_type not in _CASHLESS_FLOW_TYPES and not rsu_linked_vest_key(ev.detail):
                # Sell-to-cover proceeds went to the tax on the vest.
                day_cash[ev.trade_date][holding].sold.append(cash_fill(ev, outside))
        elif ev.event_type == "INTEREST":
            if inst.kind in CASH_LEDGER_KINDS:
                balance_interest.append(ev)
            elif ev.amount > ZERO:
                received = max(ZERO, ev.amount - ev.fees)
                add_flow(ev.trade_date, -received)
                day_cash[ev.trade_date][holding].income += received
    for (_group_idx, flow_day), net_flow in nps_group_day_flow.items():
        if net_flow != ZERO:
            add_flow(flow_day, net_flow)
    for (flow_day, flow_inst_id), net_units in inside_net_units.items():
        if net_units == ZERO:
            continue
        pt = price_on(ledger, flow_inst_id, flow_day, pan=pan)
        if pt is not None:
            add_flow(flow_day, net_units * pt.price)
        else:
            add_flow(flow_day, inside_fallback[(flow_day, flow_inst_id)])
    for flow_day, cash_by_holding in day_cash.items():
        switched = _cash_switched(cash_by_holding.values())
        if switched > ZERO:
            inflows[flow_day] -= switched
            outflows[flow_day] -= switched
    # Interest on a holding's first day was not earned by anything counted before that day.
    credited: dict[date, Decimal] = defaultdict(Decimal)
    for ev in balance_interest:
        if (
            ev.amount > ZERO
            and first_date_by_holding[(ev.account_id, ev.instrument_id)] < ev.trade_date
        ):
            credited[ev.trade_date] += ev.amount

    if first_event_date is None:
        if first_any_date is None:
            return TwrSeries(
                twr_pct=None,
                annualised=False,
                benchmark_twr_pct=None,
                points=[],
                fx_excluded_ids=fx_excl_ids,
                fx_missing_dates=fx_excl_map,
                split_excluded_ids=_split_excluded,
                split_date_ids=_split_date,
            )
        # Everything in scope is left out: no return, but the value and invested amounts still chart.
        first_event_date = first_any_date

    eff_start = max(start, first_event_date)
    # No day has passed with money in the counted instruments: there is no return to show, and a
    # Nifty figure beside nothing would read as a made-up gap.
    if eff_start >= end:
        end_fx_missing: dict[int, set[int]] = {}
        end_split_unsafe: dict[int, set[int]] = {}
        end_split_missing: dict[int, set[int]] = {}
        val, inv = _portfolio_values_on_dates(
            ledger,
            [end],
            pan=pan,
            bucket=bucket,
            fx_missing_by_date=end_fx_missing,
            split_unsafe=end_split_unsafe,
            split_missing_by_date=end_split_missing,
        )[0]
        split_excluded = _split_excluded | end_split_missing.get(0, set())
        split_date = (_split_date | end_split_unsafe.get(0, set())) - split_excluded
        if end_fx_missing.get(0):
            for iid in end_fx_missing[0]:
                fx_excl_map.setdefault(iid, end)
            return TwrSeries(
                twr_pct=None,
                annualised=False,
                benchmark_twr_pct=None,
                points=[],
                fx_excluded_ids=frozenset(fx_excl_map),
                fx_missing_dates=fx_excl_map,
                split_excluded_ids=split_excluded,
                split_date_ids=split_date,
            )
        if end_split_unsafe or end_split_missing:
            return TwrSeries(
                twr_pct=None,
                annualised=False,
                benchmark_twr_pct=None,
                points=[],
                fx_excluded_ids=fx_excl_ids,
                fx_missing_dates=fx_excl_map,
                split_excluded_ids=split_excluded,
                split_date_ids=split_date,
            )
        try:
            with localcontext() as ctx:
                ctx.prec = 120
                ctx.Emax = 999_999_999
                ctx.Emin = -999_999_999
                point = TwrPoint(
                    as_of=end,
                    portfolio_value=val.quantize(Decimal("0.01")),
                    invested=inv.quantize(Decimal("0.01")),
                    twr_pct=None,
                    benchmark_pct=None,
                )
        except (DecimalException, OverflowError, ValueError):
            return TwrSeries(
                twr_pct=None,
                annualised=False,
                benchmark_twr_pct=None,
                points=[],
                fx_excluded_ids=fx_excl_ids,
                fx_missing_dates=fx_excl_map,
                split_excluded_ids=split_excluded,
                split_date_ids=split_date,
            )
        return TwrSeries(
            twr_pct=None,
            annualised=False,
            benchmark_twr_pct=None,
            points=[point],
            fx_excluded_ids=fx_excl_ids,
            fx_missing_dates=fx_excl_map,
            split_excluded_ids=split_excluded,
            split_date_ids=split_date,
        )

    # The day before new money arrives is valued too, so gains since the last sample are not
    # divided by money that was not there yet. Without a recent price that day, the arrival day's
    # price stands in: the change since the old price belongs to what was held before.
    before_inflows = {d - timedelta(days=1) for d, amount in inflows.items() if amount}
    dates = _sample_dates(eff_start, end, inflows.keys() | outflows.keys() | before_inflows)
    dates = sorted({*dates, *(d for d in _also_sample if d >= eff_start)})
    bench_id = _benchmark_instrument_id(ledger)
    bench_start = (
        latest_price(ledger, bench_id, eff_start, max_step_back_days=15) if bench_id else None
    )
    if bench_id and bench_start is None:
        for bp in ledger.prices_by_inst.get(bench_id, []):
            if bp.as_of >= eff_start:
                bench_start = bp
                break
    bench_by_date = {
        d: pt
        for d in (dates if bench_id and bench_start is not None else ())
        if (pt := latest_price(ledger, bench_id, d, max_step_back_days=15)) is not None
    }
    if bench_start is not None and any(
        pt.source != bench_start.source for pt in bench_by_date.values()
    ):
        # A fund's NAV and index points can't be compared: no figure until the next sync.
        bench_start = None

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
            linked = False  # whether any step had money in the counted instruments at its start
            invalid_twr = False
            points: list[TwrPoint] = []
            old_price_ids: set[int] = set()
            required_dates = (
                {eff_start, end} | inflows.keys() | outflows.keys() | before_inflows
            )
            chart_fx_missing: dict[int, set[int]] = {}
            chart_split_unsafe: dict[int, set[int]] = {}
            chart_split_missing: dict[int, set[int]] = {}
            values = _portfolio_values_on_dates(
                ledger,
                dates,
                pan=pan,
                bucket=bucket,
                # The price on the last day has its own `price_stale` rule.
                price_needed_on=(
                    {eff_start}
                    | {d for flows in (inflows, outflows) for d, amount in flows.items() if amount}
                )
                - {end},
                old_price_ids=old_price_ids,
                next_day_price_on=before_inflows,
                fx_missing_by_date=chart_fx_missing,
                split_unsafe=chart_split_unsafe,
                split_missing_by_date=chart_split_missing,
            )
            if twr_left_out:
                chain_fx_missing: dict[int, set[int]] = {}
                chain_split_unsafe: dict[int, set[int]] = {}
                chain_split_missing: dict[int, set[int]] = {}
                chain_values = _portfolio_values_on_dates(
                    ledger,
                    dates,
                    pan=pan,
                    bucket=bucket,
                    exclude_instruments=twr_left_out,
                    next_day_price_on=before_inflows,
                    fx_missing_by_date=chain_fx_missing,
                    split_unsafe=chain_split_unsafe,
                    split_missing_by_date=chain_split_missing,
                )
            else:
                chain_fx_missing = chart_fx_missing
                chain_split_unsafe = chart_split_unsafe
                chain_split_missing = chart_split_missing
                chain_values = values

            # Exclude any instrument that lacks an FX rate, or a price after a split, on a required
            # date (start, end, a flow date, or the day before an inflow). Record it so callers
            # (Summary TWR count and Quality) always report the exclusion rather than calling TWR
            # exact. Non-flow monthly sample dates that lack either are simply skipped.
            newly_excluded_fx: dict[int, date] = {}
            for idx_d, missing_ids in chain_fx_missing.items():
                day_d = dates[idx_d]
                if day_d in required_dates:
                    for iid in missing_ids:
                        if iid not in newly_excluded_fx or day_d < newly_excluded_fx[iid]:
                            newly_excluded_fx[iid] = day_d
            unrecorded, misdated = (
                {
                    iid
                    for idx_d, missing_ids in by_date.items()
                    if dates[idx_d] in required_dates
                    for iid in missing_ids
                }
                for by_date in (chain_split_missing, chain_split_unsafe)
            )
            if unrecorded or misdated:
                # Its merger or demerger partner goes too: alone, that one's units would look
                # like a gain.
                credited = {
                    iid
                    for effect in twr_rep.share_action_effects
                    if effect.units_after > ZERO
                    and (not pan or ledger.accounts[effect.account_id].owner_pan == pan)
                    for iid in (effect.source_instrument_id, effect.new_instrument_id)
                }
                unrecorded |= connected_shares(ledger, unrecorded) & credited
                misdated |= connected_shares(ledger, misdated) & credited
            # Days where a chart point would have to stand in for a price nobody has.
            uncharted = chart_fx_missing.keys() | chart_split_unsafe.keys() | chart_split_missing.keys()
            # Leaving one out can move the period's start, so this repeats until none is new.
            # A misdated split waits for the others: the amounts charted are then settled.
            others_new = bool((set(newly_excluded_fx) | unrecorded) - set(twr_left_out))
            misdated_new = not others_new and bool(misdated - set(twr_left_out))
            if others_new or misdated_new:
                left_out_too = misdated if misdated_new else set()
                merged_fx = dict(fx_excl_map)
                for iid, day_d in newly_excluded_fx.items():
                    if iid not in merged_fx or day_d < merged_fx[iid]:
                        merged_fx[iid] = day_d
                amounts = [
                    (d, val.quantize(Decimal("0.01")), inv.quantize(Decimal("0.01")))
                    for i, (d, (val, inv)) in enumerate(zip(dates, values, strict=True))
                    if misdated_new and i not in uncharted
                ]
                rest = _twr_and_series_impl(
                    ledger,
                    start,
                    end,
                    pan=pan,
                    bucket=bucket,
                    max_points=None if misdated_new else max_points,
                    replay=replay,
                    twr_left_out=twr_left_out | set(newly_excluded_fx) | unrecorded | left_out_too,
                    _fx_excluded_dates=merged_fx,
                    _split_excluded=_split_excluded | unrecorded,
                    _split_date=(_split_date | left_out_too) - (_split_excluded | unrecorded),
                    _also_sample=[d for d, _val, _inv in amounts] if misdated_new else _also_sample,
                )
                if not misdated_new:
                    return rest
                # Only the return leaves a misdated share out. Value and invested are amounts,
                # charted on the same days whether or not its split date has been checked.
                returns_on = {pt.as_of: pt for pt in rest.points}
                points = [
                    TwrPoint(
                        as_of=d,
                        portfolio_value=val,
                        invested=inv,
                        twr_pct=returns_on[d].twr_pct if d in returns_on else None,
                        benchmark_pct=returns_on[d].benchmark_pct if d in returns_on else None,
                    )
                    for d, val, inv in amounts
                ]
                return replace(
                    rest, points=_downsample(points, max_points) if max_points else points
                )

            chain_seen_first = False
            for i, d in enumerate(dates):
                val, inv = values[i]
                chain_val = chain_values[i][0]
                # A step passes over a day with no usable total. Money moved on none of them:
                # a share short of a value on such a day is left out above.
                if (
                    i not in chain_fx_missing
                    and i not in chain_split_missing
                    and i not in chain_split_unsafe
                ):
                    if chain_seen_first:
                        if prev_val > ZERO:
                            linked = True
                            # Money in counts from the start of the day and money out until its end.
                            # Dividing by `prev_val` alone would put the day's change on new money
                            # onto what was held before, however small that was. Interest credited to
                            # a balance that day is linked first: the new money did not earn it.
                            start_val = prev_val + credited.get(d, ZERO)
                            sub_return = (
                                (start_val / prev_val)
                                * (chain_val + outflows.get(d, ZERO))
                                / (start_val + inflows.get(d, ZERO))
                            )
                            if sub_return < ZERO:
                                invalid_twr = True
                            elif sub_return == ZERO:
                                cumulative_factor = ZERO
                            else:
                                cumulative_factor *= sub_return
                        elif (
                            linked
                            and cumulative_factor == ZERO
                            and chain_val > ZERO
                            and inflows.get(d, ZERO) == ZERO
                        ):
                            # A portfolio that hit zero without a withdrawal and then regained value
                            # with no new money reflects a zero-price gap rather than a real wipeout.
                            invalid_twr = True
                    prev_val = chain_val
                    chain_seen_first = True

                if i in uncharted:
                    # Omit chart points that cannot be valued rather than plotting cost.
                    continue

                bench_pct: Decimal | None = None
                if bench_start and bench_start.price > ZERO and d >= bench_start.as_of:
                    b_pt = bench_by_date.get(d)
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

            if not linked or invalid_twr:
                # Nothing counted was held in this period (for example it was all sold before it, or
                # what is left is left out): not 0 %, and no Nifty figure to compare with.
                return TwrSeries(
                    twr_pct=None,
                    annualised=False,
                    benchmark_twr_pct=None,
                    points=[
                        TwrPoint(
                            as_of=pt.as_of,
                            portfolio_value=pt.portfolio_value,
                            invested=pt.invested,
                            twr_pct=None,
                            benchmark_pct=None,
                        )
                        for pt in (_downsample(points, max_points) if max_points else points)
                    ],
                    fx_excluded_ids=fx_excl_ids,
                    fx_missing_dates=fx_excl_map,
                    split_excluded_ids=_split_excluded,
                    split_date_ids=_split_date,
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
            if bench_start and bench_start.price > ZERO:
                b_end = bench_by_date.get(end)
                if b_end is not None and b_end.as_of > bench_start.as_of:
                    bench_span_days = (b_end.as_of - bench_start.as_of).days
                    bench_aligned = bench_start.as_of <= eff_start + timedelta(days=15)
                    ratio = float(b_end.price / bench_start.price)
                    if annualised:
                        # Annualise only when the benchmark covers the period (with 15-day
                        # holiday slack) or spans at least a full year of observations.
                        if (
                            ratio > 0
                            and math.isfinite(ratio)
                            and (
                                bench_span_days >= 365
                                or (bench_aligned and bench_span_days >= 350)
                            )
                        ):
                            b_ann = (ratio ** (365.0 / bench_span_days)) - 1.0
                            bench_headline = (
                                Decimal(str(round(b_ann * 100.0, 1)))
                                if math.isfinite(b_ann)
                                else None
                            )
                    elif bench_aligned:
                        bench_headline = (
                            (b_end.price / bench_start.price - Decimal("1")) * HUNDRED
                        ).quantize(Decimal("0.1"))

            return TwrSeries(
                twr_pct=headline_twr,
                annualised=annualised,
                benchmark_twr_pct=bench_headline,
                points=_downsample(points, max_points) if max_points else points,
                benchmark_label=benchmark_label(bench_start.source) if bench_start else None,
                old_price_ids=frozenset(old_price_ids - set(twr_left_out)),
                fx_excluded_ids=fx_excl_ids,
                fx_missing_dates=fx_excl_map,
                split_excluded_ids=_split_excluded,
                split_date_ids=_split_date,
            )
    except (DecimalException, OverflowError, ValueError):
        return TwrSeries(
            twr_pct=None,
            annualised=False,
            benchmark_twr_pct=None,
            points=[],
            fx_excluded_ids=fx_excl_ids,
            fx_missing_dates=fx_excl_map,
            split_excluded_ids=_split_excluded,
            split_date_ids=_split_date,
        )


@dataclass(frozen=True, slots=True)
class PortfolioTotals:
    """Net worth, invested, gain and XIRR for a list of holdings, without made-up costs.

    `net_worth` values every priced holding. Invested and gain cover only holdings whose cost is
    known and which have a price. A holding with no price counts in `unpriced_count` only, whatever
    its cost; `cost_unknown_count`/`cost_unknown_value` cover only priced holdings with an unknown
    cost. XIRR also leaves out every instrument that `returns_left_out()` lists
    (`xirr_excluded_count`), and TWR the ones with a disposal reason (`twr_excluded_count`);
    `left_out_counts` says how many for each reason code.
    See core/ledger/quality.py. Web and MCP both use this.
    """

    net_worth: Decimal | None
    invested: Decimal | None
    gain: Decimal | None
    gain_pct: Decimal | None
    cost_unknown_count: int
    cost_unknown_value: Decimal
    unpriced_count: int
    # Those of `unpriced_count` left without a value by a missing exchange rate.
    rate_missing_count: int
    xirr: XirrResult
    xirr_excluded_count: int
    twr_excluded_count: int = 0
    left_out_counts: tuple[tuple[str, int], ...] = ()
    # Fixed-deposit balances with no transactions: in net worth, not in invested or gain.
    fd_snapshot_value: Decimal | None = None
    bonus_stripping_adjustment: Decimal = ZERO


def _portfolio_totals_impl(
    ledger: Ledger,
    holdings_list: list,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    replay: ReplayResult | None = None,
) -> PortfolioTotals:
    valued = [h for h in holdings_list if h.market_value is not None]
    unpriced_h = [h for h in holdings_list if h.market_value is None]
    net_worth: Decimal | None = sum((h.market_value for h in valued), ZERO)
    if holdings_list and not valued:
        net_worth = None

    # A holding with no price counts only in unpriced_count, whatever its cost; unknown cost
    # then counts only priced holdings, and its value is the value of those priced holdings.
    cost_unknown_h = [h for h in valued if h.cost_basis is None and not h.balance_only]
    snapshots = [h.market_value for h in valued if h.balance_only]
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
        # Unrealized gain follows the tax cost (which includes a bonus-stripping adjustment),
        # while invested stays what the person paid.
        gain = sum(
            (
                h.unrealized_gain
                for h in eligible
                if h.unrealized_gain is not None
            ),
            ZERO,
        )
    tax_invested = sum(
        (
            h.tax_cost_basis if h.tax_cost_basis is not None else h.cost_basis
            for h in eligible
        ),
        ZERO,
    )
    gain_pct = (
        (gain / tax_invested * HUNDRED)
        if gain is not None and tax_invested and tax_invested > ZERO
        else None
    )

    # XIRR needs the value and the flows of the same instruments: both leave out `left_out`.
    left_out = returns_left_out(ledger, replay, pan=pan, bucket=bucket)
    left_out_ids = left_out.xirr_ids
    counted = left_out.counted_ids({h.instrument_id for h in holdings_list})
    xirr_value = (
        sum((h.market_value for h in valued if h.instrument_id not in left_out_ids), ZERO)
        if net_worth is not None
        else None
    )
    cfs = portfolio_cashflows(
        ledger,
        pan=pan,
        bucket=bucket,
        current_value=xirr_value,
        exclude_instruments=left_out_ids,
    )
    return PortfolioTotals(
        net_worth=net_worth,
        invested=invested,
        gain=gain,
        gain_pct=gain_pct,
        cost_unknown_count=len(cost_unknown_h),
        cost_unknown_value=sum((h.market_value or ZERO for h in cost_unknown_h), ZERO),
        unpriced_count=len(unpriced_h),
        rate_missing_count=sum(h.fx_missing_date is not None for h in unpriced_h),
        xirr=xirr(cfs),
        xirr_excluded_count=len(counted),
        twr_excluded_count=len(left_out.twr_ids),
        left_out_counts=left_out.reason_counts(counted),
        fd_snapshot_value=sum(snapshots, ZERO) if snapshots else None,
        bonus_stripping_adjustment=sum(
            (h.bonus_stripping_adjustment for h in holdings_list), ZERO
        ),
    )


def portfolio_totals(
    ledger: Ledger,
    holdings_list: list,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    replay: ReplayResult | None = None,
) -> PortfolioTotals:
    """Net worth, invested, gain and XIRR for a list of holdings, without made-up costs.

    `net_worth` values every priced holding. Invested and gain cover only holdings whose cost is
    known and which have a price. A holding with no price counts in `unpriced_count` only, whatever
    its cost; `cost_unknown_count`/`cost_unknown_value` cover only priced holdings with an unknown
    cost. XIRR also leaves out the instruments of `returns_left_out()` (`xirr_excluded_count`).
    Pass the `replay` the holdings came from, if any.
    See core/ledger/quality.py. Web and MCP both use this.
    """
    require_rupee_ledger(ledger, "portfolio_totals")
    with localcontext() as ctx:
        # Accepted 15-digit edits can push products past the default 28-digit context; TWR/XIRR
        # still report unknown if they overflow, while totals stay computable.
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        return _portfolio_totals_impl(ledger, holdings_list, pan=pan, bucket=bucket, replay=replay)


@dataclass(frozen=True, slots=True)
class DayChangeSummary:
    """Portfolio day change over exactly the holdings that have a day change.

    `change_pct` divides by the previous value of those holdings only (units and bonus shares due,
    times the previous price, as `day_change` counts them),
    never by total net worth, so one-NAV funds, unpriced holdings and cash-ledger buckets do not
    dilute it. `dates` are the distinct latest price dates of the contributing holdings.
    """

    change: Decimal | None
    change_pct: Decimal | None
    holdings_count: int
    dates: tuple[date, ...]


def day_change_summary(holdings_list: list[HoldingSummary]) -> DayChangeSummary:
    if any(normalize_currency(getattr(h, "currency", "INR")) != "INR" for h in holdings_list):
        raise ValueError(
            "day_change_summary requires rupee holdings (basis='book' or 'tax'), not native currency."
        )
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
            (
                (h.units + h.pending_bonus_units) * h.prev_close
                for h in contributors
                if h.prev_close is not None
            ),
            ZERO,
        )
        pct = (change / previous_value * HUNDRED) if previous_value > ZERO else None
        dates = tuple(sorted({h.price_date for h in contributors if h.price_date is not None}))
        return DayChangeSummary(
            change=change, change_pct=pct, holdings_count=len(contributors), dates=dates
        )
