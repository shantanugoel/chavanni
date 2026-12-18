"""VRO-grade Look-through portfolio analysis, SEBI Feb-2026 MF overlap, and Plan Audit."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext

from chavanni.core.feeds.equity_metadata import classify_etf_metadata
from chavanni.core.ledger.engine import compute_holdings, replay_lots
from chavanni.core.ledger.models import (
    HUNDRED,
    ZERO,
    HoldingSummary,
    Ledger,
    MfHoldingRow,
    classify_asset_label,
)


@dataclass(frozen=True, slots=True)
class UnderlyingExposure:
    isin: str
    name: str
    sector: str
    market_cap: str
    direct_value: Decimal
    mf_value: Decimal
    total_value: Decimal
    direct_pct: Decimal
    mf_pct: Decimal
    total_pct: Decimal
    fund_names: tuple[str, ...]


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
    total_equity_value: Decimal
    total_portfolio_value: Decimal
    effective_stocks: Decimal | None
    top_10_concentration_pct: Decimal | None
    underlying_stocks: list[UnderlyingExposure]
    mf_schemes: list[tuple[int, str, Decimal]]
    overlap_matrix: list[OverlapCell]
    asset_allocation: list[BreakdownSlice]
    sector_allocation: list[BreakdownSlice]
    market_cap_allocation: list[BreakdownSlice]
    plan_audit: list[PlanAuditRow]
    regular_plan_value: Decimal
    estimated_annual_commission_drag: Decimal


def overlap(a: list[MfHoldingRow], b: list[MfHoldingRow]) -> tuple[Decimal, int]:
    """SEBI Feb-2026 mutual fund overlap formula: Σ min(wA_i, wB_i), excluding hedged equity."""
    with localcontext() as ctx:
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        wa: dict[str, Decimal] = defaultdict(Decimal)
        for r in a:
            if not r.is_hedged and r.asset_type == "equity":
                wa[r.holding_isin] += r.weight
        wb: dict[str, Decimal] = defaultdict(Decimal)
        for r in b:
            if not r.is_hedged and r.asset_type == "equity":
                wb[r.holding_isin] += r.weight
        common = set(wa.keys()) & set(wb.keys())
        total = sum((min(wa[k], wb[k]) for k in common), ZERO)
        return total.quantize(Decimal("0.1")), len(common)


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


def compute_look_through(
    ledger: Ledger,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    holdings_list: list[HoldingSummary] | None = None,
) -> LookThroughReport:
    """Compute look-through equity exposure, SEBI overlap, sector/market-cap splits, and plan audit."""
    with localcontext() as ctx:
        # Accepted 15-digit event edits can make values exceed the default 28-digit context.
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        return _compute_look_through(
            ledger, pan=pan, bucket=bucket, holdings_list=holdings_list
        )


def _compute_look_through(
    ledger: Ledger,
    *,
    pan: str | None = None,
    bucket: str | None = None,
    holdings_list: list[HoldingSummary] | None = None,
) -> LookThroughReport:
    if holdings_list is None:
        rep = replay_lots(ledger)
        holdings_list = compute_holdings(ledger, rep, pan=pan, bucket=bucket)

    total_portfolio = sum(
        (h.market_value for h in holdings_list if h.market_value is not None and h.market_value > ZERO),
        ZERO,
    )

    # 1. Asset allocation across portfolio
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
            value=v.quantize(Decimal("0.01")),
            pct=((v / total_portfolio * HUNDRED).quantize(Decimal("0.1")) if total_portfolio > ZERO else ZERO),
        )
        for k, v in sorted(bucket_totals.items(), key=lambda x: x[1], reverse=True)
    ]

    # 2. Direct equity + MF look-through aggregation
    inst_meta_by_isin: dict[str, tuple[str | None, str | None]] = {}
    for inst in ledger.instruments.values():
        if not inst.isin:
            continue
        sec_clean = inst.sector.strip() if inst.sector and inst.sector.strip() and inst.sector.strip() != "Unclassified" else None
        cap_clean = inst.market_cap.strip() if inst.market_cap and inst.market_cap.strip() and inst.market_cap.strip() != "Unclassified" else None
        if sec_clean or cap_clean:
            prev_s, prev_c = inst_meta_by_isin.get(inst.isin.upper(), (None, None))
            inst_meta_by_isin[inst.isin.upper()] = (prev_s or sec_clean, prev_c or cap_clean)

    direct_by_isin: dict[str, Decimal] = defaultdict(Decimal)
    mf_by_isin: dict[str, Decimal] = defaultdict(Decimal)
    name_by_isin: dict[str, str] = {}
    sector_by_isin: dict[str, str] = {}
    cap_by_isin: dict[str, str] = {}
    funds_by_isin: dict[str, set[str]] = defaultdict(set)

    mf_schemes: list[tuple[int, str, Decimal]] = []
    mf_latest_rows: dict[int, list[MfHoldingRow]] = {}
    plan_audit: list[PlanAuditRow] = []
    regular_val = ZERO
    total_drag = ZERO

    for h in holdings_list:
        val = h.market_value or ZERO
        if val <= ZERO:
            continue
        if h.kind in ("equity", "etf") and h.scheme_basis == "equity_oriented":
            key = (h.isin.upper() if h.isin else None) or h.ticker or f"INST:{h.instrument_id}"
            direct_by_isin[key] += val
            name_by_isin[key] = h.name
            sec_clean = h.sector.strip() if h.sector and h.sector.strip() and h.sector.strip() != "Unclassified" else None
            cap_clean = h.market_cap.strip() if h.market_cap and h.market_cap.strip() and h.market_cap.strip() != "Unclassified" else None
            if h.kind == "etf" and (not sec_clean or not cap_clean):
                etf_sec, etf_cap = classify_etf_metadata(h.name, h.ticker, h.category)
                sec_clean = sec_clean or etf_sec
                cap_clean = cap_clean or etf_cap
            if sec_clean:
                sector_by_isin.setdefault(key, sec_clean)
            if cap_clean:
                cap_by_isin.setdefault(key, cap_clean)
        elif h.kind == "mutual_fund":
            plan_t = (h.plan_type or ("regular" if "regular" in h.name.lower() else "direct")).lower()
            drag: Decimal | None = None
            if plan_t == "regular":
                regular_val += val
                # Conservative 0.75% typical distributor commission spread, capped by scheme TER if known
                spread = Decimal("0.0075")
                if h.ter is not None and h.ter > ZERO:
                    spread = min(spread, h.ter / HUNDRED)
                drag = (val * spread).quantize(Decimal("0.01"))
                total_drag += drag
            plan_audit.append(
                PlanAuditRow(
                    instrument_id=h.instrument_id,
                    scheme_name=h.name,
                    isin=h.isin,
                    plan_type=plan_t,
                    market_value=val.quantize(Decimal("0.01")),
                    ter=h.ter,
                    estimated_annual_drag=drag,
                )
            )
            latest_rows = _latest_month_rows(ledger.mf_holdings.get(h.instrument_id, []))
            if latest_rows:
                mf_schemes.append((h.instrument_id, h.name, val))
                mf_latest_rows[h.instrument_id] = latest_rows
                for row in latest_rows:
                    if row.is_hedged or row.asset_type != "equity":
                        continue
                    h_isin = row.holding_isin.upper()
                    contrib = val * (row.weight / HUNDRED)
                    mf_by_isin[h_isin] += contrib
                    name_by_isin.setdefault(h_isin, row.holding_name)
                    inst_sec, inst_cap = inst_meta_by_isin.get(h_isin, (None, None))
                    row_sec = row.sector.strip() if row.sector and row.sector.strip() and row.sector.strip() != "Unclassified" else None
                    row_cap = row.market_cap.strip() if row.market_cap and row.market_cap.strip() and row.market_cap.strip() != "Unclassified" else None
                    if row_sec or inst_sec:
                        sector_by_isin.setdefault(h_isin, row_sec or inst_sec or "Unclassified")
                    if row_cap or inst_cap:
                        cap_by_isin.setdefault(h_isin, row_cap or inst_cap or "Unclassified")
                    funds_by_isin[h_isin].add(h.name)

    all_isins = sorted(set(direct_by_isin.keys()) | set(mf_by_isin.keys()))
    total_equity = sum((direct_by_isin[k] + mf_by_isin[k] for k in all_isins), ZERO)

    underlying: list[UnderlyingExposure] = []
    sector_totals: dict[str, Decimal] = defaultdict(Decimal)
    cap_totals: dict[str, Decimal] = defaultdict(Decimal)

    for isin in all_isins:
        d_val = direct_by_isin[isin]
        m_val = mf_by_isin[isin]
        t_val = d_val + m_val
        inst_sec, inst_cap = inst_meta_by_isin.get(isin, (None, None))
        sec = sector_by_isin.get(isin) or inst_sec or "Unclassified"
        cap = cap_by_isin.get(isin) or inst_cap or "Unclassified"
        sector_totals[sec] += t_val
        cap_totals[cap] += t_val
        underlying.append(
            UnderlyingExposure(
                isin=isin,
                name=name_by_isin.get(isin, isin),
                sector=sec,
                market_cap=cap,
                direct_value=d_val.quantize(Decimal("0.01")),
                mf_value=m_val.quantize(Decimal("0.01")),
                total_value=t_val.quantize(Decimal("0.01")),
                direct_pct=((d_val / total_equity * HUNDRED).quantize(Decimal("0.01")) if total_equity > ZERO else ZERO),
                mf_pct=((m_val / total_equity * HUNDRED).quantize(Decimal("0.01")) if total_equity > ZERO else ZERO),
                total_pct=((t_val / total_equity * HUNDRED).quantize(Decimal("0.01")) if total_equity > ZERO else ZERO),
                fund_names=tuple(sorted(funds_by_isin.get(isin, set()))),
            )
        )

    underlying.sort(key=lambda u: u.total_value, reverse=True)
    weights = [u.total_value / total_equity for u in underlying] if total_equity > ZERO else []
    eff_stocks = effective_stocks(weights)
    top_10 = (
        sum((u.total_pct for u in underlying[:10]), ZERO).quantize(Decimal("0.1"))
        if underlying
        else None
    )

    sector_allocation = [
        BreakdownSlice(
            label=k,
            value=v.quantize(Decimal("0.01")),
            pct=((v / total_equity * HUNDRED).quantize(Decimal("0.1")) if total_equity > ZERO else ZERO),
        )
        for k, v in sorted(sector_totals.items(), key=lambda x: x[1], reverse=True)
    ]

    cap_allocation = [
        BreakdownSlice(
            label=k,
            value=v.quantize(Decimal("0.01")),
            pct=((v / total_equity * HUNDRED).quantize(Decimal("0.1")) if total_equity > ZERO else ZERO),
        )
        for k, v in sorted(cap_totals.items(), key=lambda x: x[1], reverse=True)
    ]

    # 3. Pairwise MF overlap matrix (only schemes with unhedged equity exposure)
    equity_mf_schemes = [
        (iid, name, val)
        for iid, name, val in mf_schemes
        if any(not r.is_hedged and r.asset_type == "equity" for r in mf_latest_rows[iid])
    ]
    overlap_matrix: list[OverlapCell] = []
    for i in range(len(equity_mf_schemes)):
        id_a, name_a, _ = equity_mf_schemes[i]
        for j in range(len(equity_mf_schemes)):
            id_b, name_b, _ = equity_mf_schemes[j]
            if i == j:
                pct, cnt = overlap(mf_latest_rows[id_a], mf_latest_rows[id_a])
            else:
                pct, cnt = overlap(mf_latest_rows[id_a], mf_latest_rows[id_b])
            overlap_matrix.append(
                OverlapCell(
                    scheme_a_id=id_a,
                    scheme_a_name=name_a,
                    scheme_b_id=id_b,
                    scheme_b_name=name_b,
                    overlap_pct=pct,
                    common_stocks=cnt,
                )
            )

    return LookThroughReport(
        total_equity_value=total_equity.quantize(Decimal("0.01")),
        total_portfolio_value=total_portfolio.quantize(Decimal("0.01")),
        effective_stocks=eff_stocks,
        top_10_concentration_pct=top_10,
        underlying_stocks=underlying,
        mf_schemes=mf_schemes,
        overlap_matrix=overlap_matrix,
        asset_allocation=asset_allocation,
        sector_allocation=sector_allocation,
        market_cap_allocation=cap_allocation,
        plan_audit=sorted(plan_audit, key=lambda p: (0 if p.plan_type == "regular" else 1, -p.market_value)),
        regular_plan_value=regular_val.quantize(Decimal("0.01")),
        estimated_annual_commission_drag=total_drag.quantize(Decimal("0.01")),
    )
