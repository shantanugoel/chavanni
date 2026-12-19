"""Portfolio, holdings, events and instrument routes."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Request,
)

from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.lookthrough import compute_look_through
from chavanni.core.analytics.returns import (
    INFLOW_TYPES,
    OUTFLOW_TYPES,
    day_change_summary,
    portfolio_totals,
    returns_left_out,
    twr_and_series,
)
from chavanni.core.analytics.risk_notes import compute_risk_notes
from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.jobs import latest_feed_check, latest_feed_data_date
from chavanni.core.ledger import corporate_actions as corp_actions
from chavanni.core.ledger.engine import (
    CASH_LEDGER_KINDS,
    compute_holdings,
    compute_reconcile,
    compute_unmatched_sales,
    event_facts,
    has_scope_events,
    held_instrument_ids,
    indian_fy,
    load_ledger,
    replay_lots,
    scheme_class_on,
)
from chavanni.core.ledger.fmv_2018 import USER_SOURCE as FMV_USER_SOURCE
from chavanni.core.ledger.fmv_2018 import (
    fmv_2018_source_label,
    format_fmv_value,
)
from chavanni.core.ledger.models import (
    HUNDRED,
    ZERO,
    classify_asset_label,
    is_etf_instrument,
)
from chavanni.core.ledger.mutations import (
    ShortfallRequiredError,
    check_new_shortfalls,
    delete_events,
    edit_event,
    format_event_decimal,
    insert_manual_event,
    parse_event_date,
    parse_event_decimal,
    remove_instrument_events,
    unmatched_units_by_key,
    validate_epf_amounts,
    validate_epf_opening_balance,
    validate_event_values,
)
from chavanni.core.ledger.quality import (
    COST_UNKNOWN,
    PURCHASE_DATE_UNKNOWN,
    RETURN_LEFT_OUT_LABELS,
    TWR_LEFT_OUT_REASONS,
    UNITS_MISMATCH,
    event_quality,
    figure_quality,
    fmv_2018_split_label,
    holding_quality,
    instrument_fmv_2018_applicable,
    mismatch_reasons,
    provenance_dates,
    quality_payload,
    reasons_except,
    returns_quality,
    statement_display_amount,
)
from chavanni.core.log_redaction import redact_pans
from chavanni.core.pans import pan_ids
from chavanni.core.settings import (
    get_app_settings,
)
from chavanni.core.sgb import (
    clean_sgb_exchange_prices,
    tranche_for_isin,
)
from chavanni.core.tax.bonus_stripping import (
    statement_bonus_credit_prefills,
    statement_bonus_difference_notes,
)
from chavanni.web.auth import (
    require_full_session,
)
from chavanni.web.presenters import (
    _bucket_label,
    _corporate_action_dtos,
    _display_event_amount,
    _event_dto,
    _event_quality,
    _fmt_inr_lead,
    _holding_dto,
    _lot_figures,
    _owner_pan_id,
    _pan_id_for,
    _period_start,
    _preview_dto,
    _quality_dto,
    _s,
    _scope_pan,
    _sgb_details_dto,
    _sold_out_holding,
    _staleness_limits,
    _statement_fields,
    _units_text,
    _unmatched_sale_dto,
    _validate_note_key,
)
from chavanni.web.routes.common import (
    DbDep,
    get_config,
    get_ledger_cache,
    schedule_price_refresh_if_needed,
)
from chavanni.web.schemas import (
    AccountDto,
    AllocationRowDto,
    BonusCreditPrefillDto,
    BreakdownSliceDto,
    BulkDeleteEventsRequest,
    BulkDeleteEventsResponse,
    CorporateActionDto,
    CorporateActionPreviewRequest,
    CorporateActionPreviewResponse,
    CorporateActionRequest,
    CorporateActionSavedResponse,
    CorporateActionUpdateRequest,
    DataHealthResponse,
    DeleteEventRequest,
    EventUpdateRequest,
    FreshnessChipDto,
    HoldingDetailResponse,
    HoldingDto,
    HoldingsSummaryResponse,
    InstrumentSearchDto,
    LotDto,
    ManualEventRequest,
    MetaResponse,
    MonthlyCashflowDto,
    NoteActionRequest,
    OverviewHoldingDto,
    OverviewResponse,
    PanDto,
    PendingBonusDto,
    PricePointDto,
    RecentEventDto,
    RemoveInstrumentRequest,
    RemoveInstrumentResponse,
    ReturnsLeftOutDto,
    RiskNoteDto,
    SgbDetailsDto,
    SgbDetailsUpdateRequest,
    SqliteId,
    TwrPointDto,
    UnmatchedSaleDto,
)

log = logging.getLogger(__name__)


router = APIRouter()
actions_router = APIRouter()
notes_router = APIRouter()
search_router = APIRouter()

_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_ALLOWED_MANUAL_KINDS = frozenset({"equity", "etf", "mutual_fund", "sgb", "epf", "ppf", "custom"})
_ALLOWED_MANUAL_EVENTS = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "SELL",
        "SWITCH_IN",
        "SWITCH_OUT",
        "REDEMPTION",
        "DIVIDEND",
        "DIVIDEND_REINVEST",
        "INTEREST",
        "CONTRIBUTION",
        "WITHDRAWAL",
        "TRANSFER_IN",
        "TRANSFER_OUT",
        "SGB_ISSUE",
        "RSU_VEST",
    }
)
_MAX_CHART_POINTS = 400

def _draft_from(body: CorporateActionRequest) -> corp_actions.ActionDraft:
    try:
        return corp_actions.parse_draft(
            instrument_id=body.instrument_id,
            action_kind=body.action_kind,
            ex_date=body.ex_date,
            record_date=body.record_date,
            allotment_date=body.allotment_date,
            ratio_num=body.ratio_num,
            ratio_den=body.ratio_den,
            retained_cost_pct=body.retained_cost_pct,
        )
    except corp_actions.CorporateActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/meta", response_model=MetaResponse, tags=["portfolio"])
def get_meta(request: Request, conn: DbDep) -> MetaResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    pans = [
        PanDto(
            pan=r["pan"],
            pan_id=r["pan_id"],
            label=redact_pans(str(r["label"])),
            is_primary=bool(r["is_primary"]),
        )
        for r in conn.execute("SELECT * FROM pans ORDER BY is_primary DESC, label ASC")
    ]
    accounts = [
        AccountDto(
            id=r["id"],
            kind=r["kind"],
            institution=r["institution"],
            external_id=r["external_id"],
            owner_pan=r["owner_pan"],
            status=r["status"],
        )
        for r in conn.execute("SELECT * FROM accounts WHERE status = 'active' ORDER BY institution, external_id")
    ]
    today = today_ist()
    cur_fy = indian_fy(today)
    cur_yr = int(cur_fy.split("-")[0])
    # Every year back to the first recorded transaction, and at least the last five.
    first = conn.execute(
        """
        SELECT MIN(le.trade_date) AS d FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE le.event_type != 'REVERSAL' AND a.status != 'superseded'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        """
    ).fetchone()["d"]
    first_yr = cur_yr - 4
    if first:
        first_yr = min(first_yr, int(indian_fy(date.fromisoformat(first)).split("-")[0]))
    fys = [f"{y}-{(y + 1) % 100:02d}" for y in range(cur_yr, first_yr - 1, -1)]
    return MetaResponse(
        pans=pans,
        accounts=accounts,
        available_fys=fys,
        current_fy=cur_fy,
        as_of=today.isoformat(),
        corporate_action_allotment_lead_days=corp_actions.MAX_ALLOTMENT_LEAD_DAYS,
    )


@router.get("/api/overview", response_model=OverviewResponse, tags=["portfolio"])
def get_overview(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
    period: str = Query(default="ALL"),
) -> OverviewResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    today = today_ist()
    ledger = ledger_cache.get(today)
    rep = replay_lots(ledger)
    holdings_list = compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)

    # Invested, gain and XIRR leave out holdings whose cost or purchase date is unknown
    # (core/ledger/quality.py); net worth still includes their market value.
    totals = portfolio_totals(ledger, holdings_list, pan=pan or None, bucket=bucket, replay=rep)
    net_worth_opt = totals.net_worth
    total_gain = totals.gain
    total_gain_pct = totals.gain_pct
    day_summary = day_change_summary(holdings_list)
    day_change = day_summary.change
    day_chg_pct = day_summary.change_pct

    start_d = _period_start(period.upper(), today)
    twr_res = twr_and_series(
        ledger,
        start_d,
        today,
        pan=pan or None,
        bucket=bucket,
        max_points=_MAX_CHART_POINTS,
        replay=rep,
    )
    xirr_res = totals.xirr

    staleness = _staleness_limits(conn, cfg)
    reconcile_rows_ov = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
    hq_by_inst = {
        h.instrument_id: holding_quality(
            ledger,
            h,
            replay=rep,
            reconcile_rows=reconcile_rows_ov,
            pan=pan or None,
            bucket=bucket,
            pan_id=_pan_id_for(ledger, pan) or _owner_pan_id(ledger, h.owner_pans),
            staleness_days=staleness,
        )
        for h in holdings_list
    }
    ov_pid = _pan_id_for(ledger, pan)
    has_events_ov = has_scope_events(ledger, pan=pan or None, bucket=bucket)
    scope_mismatches = mismatch_reasons(ledger, reconcile_rows_ov, pan=pan or None)
    is_empty_ov = not holdings_list and not has_events_ov and not scope_mismatches
    total_parts = reasons_except(hq_by_inst.values(), {UNITS_MISMATCH}) + scope_mismatches
    net_quality = figure_quality(
        "net_worth",
        total_parts,
        figure_known=net_worth_opt is not None,
        empty=is_empty_ov,
        pan_id=ov_pid,
    )
    day_quality = figure_quality(
        "day_change",
        total_parts,
        figure_known=day_change is not None,
        empty=is_empty_ov,
        pan_id=ov_pid,
    )
    invested_quality = figure_quality(
        "invested",
        hq_by_inst.values(),
        figure_known=totals.invested is not None,
        empty=is_empty_ov,
        pan_id=ov_pid,
    )
    gain_quality = figure_quality(
        "unrealized_gain",
        total_parts,
        figure_known=total_gain is not None,
        empty=is_empty_ov,
        pan_id=ov_pid,
    )
    ov_left_out = returns_left_out(ledger, rep, pan=pan or None, bucket=bucket)
    xirr_quality = returns_quality(
        ov_left_out,
        holdings_list,
        hq_by_inst,
        ledger=ledger,
        reconcile_rows=reconcile_rows_ov,
        pan=pan or None,
        mode="xirr",
        figure_known=xirr_res.rate_pct is not None,
        empty=is_empty_ov,
        pan_id=ov_pid,
        has_events=has_events_ov,
    )
    twr_quality = returns_quality(
        ov_left_out,
        holdings_list,
        hq_by_inst,
        ledger=ledger,
        reconcile_rows=reconcile_rows_ov,
        pan=pan or None,
        mode="twr",
        figure_known=twr_res.twr_pct is not None,
        empty=is_empty_ov,
        pan_id=ov_pid,
        has_events=has_events_ov,
    )
    provenance = provenance_dates(ledger, holdings_list, pan=pan or None)

    scope_label = (
        f"PAN {redact_pans(ledger.pans[pan].label)}" if pan and pan in ledger.pans else "Family"
    )
    if bucket != "all":
        scope_label = f"{scope_label} · {_bucket_label(bucket)}"

    if is_empty_ov:
        lead = f"{scope_label} has no holdings yet."
    elif net_worth_opt is None:
        lead = f"{scope_label} has no priced holdings yet. Sync AMFI NAVs or NSE Bhavcopy to value positions."
    else:
        twr_txt = f"{twr_res.twr_pct:.1f}%{' p.a.' if twr_res.annualised else ''}" if twr_res.twr_pct is not None else "—"
        xirr_txt = f"{xirr_res.rate_pct:.1f}%{' p.a.' if xirr_res.annualised else ''}" if xirr_res.rate_pct is not None else "—"
        if total_gain_pct is not None:
            gain_word = "up" if total_gain_pct >= ZERO else "down"
            cost_txt = f"{gain_word} {abs(total_gain_pct):.1f}% on cost"
        else:
            cost_txt = "gain unknown until costs are entered"
        lead = (
            f"{scope_label} net worth is {_fmt_inr_lead(net_worth_opt)}, {cost_txt}. "
            f"TWR · portfolio is {twr_txt}; XIRR · your money is {xirr_txt}"
        )
        if not lead.endswith("."):
            lead += "."
    if totals.cost_unknown_count:
        n_unknown = totals.cost_unknown_count
        lead += (
            f" {n_unknown} holding{'s' if n_unknown != 1 else ''} with an unknown cost "
            f"{'are' if n_unknown != 1 else 'is'} left out of invested, gain and XIRR."
        )
    if totals.unpriced_count:
        n_unpriced = totals.unpriced_count
        lead += (
            f" {n_unpriced} holding{'s' if n_unpriced != 1 else ''} with no price "
            f"{'are' if n_unpriced != 1 else 'is'} left out of invested and gain."
        )
    # Holdings whose open lots have a known cost but whose history does not (issue #84 review).
    n_date_only = sum(
        1
        for h in holdings_list
        if h.cost_basis is not None and PURCHASE_DATE_UNKNOWN in h.xirr_left_out_reasons
    )
    n_sold_cost = sum(
        1
        for h in holdings_list
        if h.cost_basis is not None
        and COST_UNKNOWN in h.xirr_left_out_reasons
        and PURCHASE_DATE_UNKNOWN not in h.xirr_left_out_reasons
    )
    if n_date_only > 0:
        lead += (
            f" XIRR also leaves out {n_date_only} holding{'s' if n_date_only != 1 else ''} "
            "with an unknown purchase date."
        )
    if n_sold_cost > 0:
        lead += (
            f" XIRR also leaves out {n_sold_cost} holding{'s' if n_sold_cost != 1 else ''} "
            "with an unknown cost for units already sold."
        )
    n_price_missing = sum(n for code, n in totals.left_out_counts if code == "price_missing")
    n_sales = max(0, totals.twr_excluded_count - n_price_missing)
    if n_sales > 0:
        lead += (
            f" XIRR and TWR leave out {n_sales} instrument{'s' if n_sales != 1 else ''} "
            "with a sale or transfer out whose price, value or earlier purchase is unknown."
        )
    if n_price_missing > 0:
        lead += (
            f" XIRR and TWR also leave out {n_price_missing} instrument"
            f"{'s' if n_price_missing != 1 else ''} with no price."
        )

    # Freshness chips (honoring live app_settings staleness overrides)
    prefs = get_app_settings(conn)
    cas_thresh = int(prefs.get("staleness_cas_days", cfg.staleness_days.get("cas_cams", 35)))
    brk_thresh = int(prefs.get("staleness_broker_days", cfg.staleness_days.get("zerodha_tradebook", 35)))
    nav_thresh = int(prefs.get("staleness_nav_days", cfg.staleness_days.get("amfi_nav", 3)))
    bhav_thresh = int(prefs.get("staleness_bhavcopy_days", cfg.staleness_days.get("nse_bhavcopy", 4)))

    chips: list[FreshnessChipDto] = []
    cas_last = max(
        (
            d
            for d in (
                ledger.import_latest_dates.get(k)
                for k in ("cas_cams", "cas_kfintech", "cas_nsdl", "cas_cdsl")
            )
            if d is not None
        ),
        default=None,
    )
    if cas_last is not None:
        cas_age = (today - cas_last).days
        chips.append(
            FreshnessChipDto(
                source_kind="cas_cams",
                label="CAMS/KFintech CAS",
                last_date=cas_last.isoformat(),
                age_days=cas_age,
                stale=(cas_age > cas_thresh),
            )
        )
    for sk, label, thresh in [
        ("zerodha_tradebook", "Zerodha", brk_thresh),
        ("cdsl_dpc9", "CDSL DPC9", brk_thresh),
    ]:
        last_d = ledger.import_latest_dates.get(sk)
        if last_d is not None:
            age = (today - last_d).days
            chips.append(
                FreshnessChipDto(
                    source_kind=sk,
                    label=label,
                    last_date=last_d.isoformat(),
                    age_days=age,
                    stale=(age > thresh),
                )
            )
    # Feed freshness chips: age is the date of the data fetched, not when the job last ran, so a
    # job that succeeds but only finds old prices still shows as old.
    for jname, label, thresh in [
        ("sync-nav", "AMFI NAV", nav_thresh),
        ("sync-bhavcopy", "NSE Bhavcopy", bhav_thresh),
    ]:
        check = latest_feed_check(conn, jname)
        ld = latest_feed_data_date(conn, jname)
        age = (today - ld).days if ld else None
        chips.append(
            FreshnessChipDto(
                source_kind=jname,
                label=label,
                last_date=ld.isoformat() if ld else None,
                age_days=age,
                stale=(age is None or age > thresh),
                last_checked_at=check.last_checked_at,
            )
        )
    bld = latest_feed_data_date(conn, "sync-benchmark")
    bage = (today - bld).days if bld else None
    chips.append(
        FreshnessChipDto(
            source_kind="sync-benchmark",
            label="Nifty 50 TRI",
            last_date=bld.isoformat() if bld else None,
            age_days=bage,
            stale=(bage is None or bage > max(nav_thresh, 5)),
            last_checked_at=latest_feed_check(conn, "sync-benchmark").last_checked_at,
        )
    )

    # Allocation table and look-through coverage
    lt = compute_look_through(
        ledger,
        pan=pan or None,
        bucket=bucket,
        holdings_list=holdings_list,
        staleness_days=staleness,
        replay=rep,
    )
    scope_mismatches_by_label: dict[str, list] = {}
    for r in reconcile_rows_ov:
        if r.status != "mismatch":
            continue
        hm = next((h for h in holdings_list if h.instrument_id == r.instrument_id), None)
        if hm is not None:
            lbl = classify_asset_label(
                hm.kind,
                hm.scheme_basis,
                name=hm.name,
                category=hm.category,
                sub_category=hm.sub_category,
                ticker=hm.ticker,
            )
        else:
            inst = ledger.instruments.get(r.instrument_id)
            if inst is None:
                continue
            lbl = classify_asset_label(
                inst.kind,
                scheme_class_on(ledger, inst.id, ledger.as_of).basis,
                name=inst.name,
                category=inst.category,
                sub_category=inst.sub_category,
                ticker=inst.ticker,
            )
        scope_mismatches_by_label.setdefault(lbl, []).extend(
            mismatch_reasons(ledger, [r], pan=pan or None)
        )
    alloc_map: dict[str, dict[str, Decimal]] = {}
    alloc_holdings: dict[str, list] = {}
    for h in holdings_list:
        lbl = classify_asset_label(
            h.kind,
            h.scheme_basis,
            name=h.name,
            category=h.category,
            sub_category=h.sub_category,
            ticker=h.ticker,
            guessed=h.scheme_basis_source == "guess",
        )
        alloc_holdings.setdefault(lbl, []).append(h)
        entry = alloc_map.setdefault(
            lbl,
            {
                "cost": ZERO,
                "adj": ZERO,
                "known_val": ZERO,
                "val": ZERO,
                "day": ZERO,
                "known": ZERO,
                "unknown": ZERO,
                "unknown_val": ZERO,
                "unpriced": ZERO,
                "priced": ZERO,
                "day_has": ZERO,
            },
        )
        if h.market_value is None:
            # A holding with no price counts only as unpriced, whatever its cost.
            entry["unpriced"] += Decimal("1")
        else:
            entry["priced"] += Decimal("1")
            entry["val"] += h.market_value
            if h.cost_basis is None:
                entry["unknown"] += Decimal("1")
                entry["unknown_val"] += h.market_value
            else:
                entry["known"] += Decimal("1")
                entry["cost"] += h.cost_basis
                entry["adj"] += h.bonus_stripping_adjustment
                entry["known_val"] += h.market_value
        if h.market_value is not None and h.day_change is not None:
            entry["day_has"] += Decimal("1")
            entry["day"] += h.day_change

    # Cost and gain per row cover only priced holdings whose cost is known, as the headline
    # invested does, so the rows add up to it; the rest is reported per row as
    # cost_unknown_* (priced) and unpriced_count (no price).
    alloc_rows: list[AllocationRowDto] = []
    tot_v = sum((v["val"] for v in alloc_map.values()), ZERO)
    for lbl, d in sorted(alloc_map.items(), key=lambda x: x[1]["val"], reverse=True):
        any_known = d["known"] > ZERO
        tax_cost = d["cost"] + d["adj"]
        ug = (d["known_val"] - tax_cost) if any_known else None
        ug_pct = (ug / tax_cost * HUNDRED) if ug is not None and tax_cost > ZERO else None
        pct = (
            (d["val"] / tot_v * HUNDRED)
            if d["priced"] > ZERO and tot_v > ZERO
            else None
        )
        alloc_rows.append(
            AllocationRowDto(
                label=lbl,
                cost_basis=(_s(d["cost"]) or "0.00") if any_known else None,
                market_value=_s(d["val"]) if d["priced"] > ZERO else None,
                pct=f"{pct:.1f}" if pct is not None else None,
                day_change=_s(d["day"]) if d["day_has"] > ZERO else None,
                unrealized_gain=_s(ug),
                unrealized_gain_pct=_s(ug_pct, 1),
                bonus_stripping_adjustment=_s(d["adj"]) or "0.00",
                cost_unknown_count=int(d["unknown"]),
                cost_unknown_value=_s(d["unknown_val"]) if d["unknown"] > ZERO else None,
                unpriced_count=int(d["unpriced"]),
                quality=_quality_dto(
                    figure_quality(
                        "allocation",
                        reasons_except(
                            (hq_by_inst[h.instrument_id] for h in alloc_holdings.get(lbl, ())),
                            {UNITS_MISMATCH},
                        )
                        + scope_mismatches_by_label.get(lbl, []),
                        figure_known=bool(alloc_holdings.get(lbl))
                        and any(h.market_value is not None for h in alloc_holdings.get(lbl, ())),
                        pan_id=ov_pid,
                    ),
                    pan_id=ov_pid,
                ),
            )
        )

    # Recent events (top 12)
    recent: list[RecentEventDto] = []
    for ev in reversed(ledger.events):
        ev = ledger.settlement_remainders.get(ev.id, ev)
        acc = ledger.accounts[ev.account_id]
        inst = ledger.instruments[ev.instrument_id]
        if pan and acc.owner_pan != pan:
            continue
        if not inst.matches_bucket(bucket):
            continue
        recent.append(
            RecentEventDto(
                id=ev.id,
                trade_date=ev.trade_date.isoformat(),
                event_type=ev.event_type,
                instrument_id=inst.id,
                instrument_name=inst.name,
                account_label=f"{acc.institution} · {acc.external_id}",
                owner_pan=acc.owner_pan,
                quantity=format_event_decimal(ev.quantity, 4),
                price=format_event_decimal(ev.price, 2),
                amount=format_event_decimal(_display_event_amount(ev), 2),
                fees=format_event_decimal(ev.fees, 2),
                source_kind=ev.source_kind,
                **_event_quality(ledger, ev),
                **_statement_fields(ev),
            )
        )
        if len(recent) >= 12:
            break

    dismissed = {
        r["note_key"]: (r["action"], r["until_date"])
        for r in conn.execute("SELECT * FROM dismissed_notes")
    }
    notes = compute_risk_notes(
        ledger,
        cfg,
        dismissed=dismissed,
        pan_ids=pan_ids(conn),
        pan=pan or None,
        holdings_list=holdings_list,
        lookthrough=lt,
        replay=rep,
    )

    # Visual dashboard slices: top holdings, gainers, losers, 12M cashflow pace
    priced_h = [h for h in holdings_list if h.market_value is not None and h.market_value > ZERO]
    tot_mv_h = sum((h.market_value for h in priced_h if h.market_value is not None), ZERO)

    def _map_ov_h(h) -> OverviewHoldingDto:
        mv = h.market_value or ZERO
        wt = (mv / tot_mv_h * HUNDRED) if tot_mv_h > ZERO else ZERO
        return OverviewHoldingDto(
            instrument_id=h.instrument_id,
            name=h.name,
            kind=h.kind,
            market_value=_s(mv) or "0.00",
            cost_basis=_s(h.cost_basis),
            weight_pct=f"{wt:.1f}",
            unrealized_gain=_s(h.unrealized_gain),
            unrealized_gain_pct=_s(h.unrealized_gain_pct, 1),
            day_change=_s(h.day_change),
            day_change_pct=_s(h.day_change_pct, 1),
            pending_bonus_note=h.pending_bonus_note,
        )

    top_holdings = [_map_ov_h(h) for h in priced_h[:8]]
    gainers = sorted(
        [h for h in priced_h if h.unrealized_gain_pct is not None and h.unrealized_gain_pct > ZERO],
        key=lambda h: h.unrealized_gain_pct or ZERO,
        reverse=True,
    )[:5]
    losers = sorted(
        [h for h in priced_h if h.unrealized_gain_pct is not None and h.unrealized_gain_pct < ZERO],
        key=lambda h: h.unrealized_gain_pct or ZERO,
    )[:5]

    # Last 12 calendar months external inflows vs outflows
    month_keys: list[tuple[int, int, str, str]] = []
    y0, m0 = today.year, today.month
    for offset in range(11, -1, -1):
        total_m = (y0 * 12 + (m0 - 1)) - offset
        yy, mm0 = divmod(total_m, 12)
        mm = mm0 + 1
        m_date = date(yy, mm, 1)
        month_keys.append((yy, mm, m_date.strftime("%Y-%m"), m_date.strftime("%b %y")))
    cf_map: dict[str, dict[str, Decimal]] = {
        mk: {"in": ZERO, "out": ZERO} for _, _, mk, _ in month_keys
    }
    first_month_start = date(month_keys[0][0], month_keys[0][1], 1)
    for ev in ledger.events:
        if ev.trade_date < first_month_start or ev.trade_date > today:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.status == "superseded":
            continue
        if pan and acc.owner_pan != pan:
            continue
        inst = ledger.instruments[ev.instrument_id]
        if not inst.matches_bucket(bucket):
            continue
        mk = f"{ev.trade_date.year:04d}-{ev.trade_date.month:02d}"
        if mk not in cf_map:
            continue
        if ev.event_type in INFLOW_TYPES:
            # Units with an unknown cost (opening balances, transfers) are not money put in.
            if event_facts(ledger, ev).cost_known:
                cf_map[mk]["in"] += ev.amount + ev.fees
        elif ev.event_type in OUTFLOW_TYPES:
            cf_map[mk]["out"] += max(ZERO, ev.amount - ev.fees)
        elif ev.event_type == "INTEREST" and inst.kind not in CASH_LEDGER_KINDS and ev.amount > ZERO:
            cf_map[mk]["out"] += max(ZERO, ev.amount - ev.fees)

    monthly_cfs = [
        MonthlyCashflowDto(
            month_key=mk,
            label=lbl,
            inflow=_s(cf_map[mk]["in"]) or "0.00",
            outflow=_s(cf_map[mk]["out"]) or "0.00",
            net=_s(cf_map[mk]["in"] - cf_map[mk]["out"]) or "0.00",
        )
        for _, _, mk, lbl in month_keys
    ]

    asset_mix_slices = [
        BreakdownSliceDto(label=s.label, value=_s(s.value) or "0.00", pct=f"{s.pct:.1f}")
        for s in lt.asset_allocation
    ]
    if not asset_mix_slices and alloc_rows:
        asset_mix_slices = [
            BreakdownSliceDto(
                label=r.label,
                value=r.market_value,
                pct=r.pct,
            )
            for r in alloc_rows
            if r.market_value is not None and r.pct is not None
        ]

    return OverviewResponse(
        as_of=today.isoformat(),
        scope_label=scope_label,
        net_worth=_s(net_worth_opt),
        total_invested=_s(totals.invested),
        total_gain=_s(total_gain),
        total_gain_pct=_s(total_gain_pct, 1),
        bonus_stripping_adjustment=_s(totals.bonus_stripping_adjustment) or "0.00",
        day_change=_s(day_change),
        day_change_pct=_s(day_chg_pct, 1),
        day_change_holdings_count=day_summary.holdings_count,
        day_change_dates=[d.isoformat() for d in day_summary.dates],
        twr_pct=_s(twr_res.twr_pct, 1),
        twr_annualised=twr_res.annualised,
        benchmark_twr_pct=_s(twr_res.benchmark_twr_pct, 1),
        xirr_pct=_s(xirr_res.rate_pct, 1),
        xirr_annualised=xirr_res.annualised,
        xirr_multi_root_warning=xirr_res.multi_root_warning,
        lead_sentence=lead,
        freshness_chips=chips,
        allocation_rows=alloc_rows,
        twr_series=[
            TwrPointDto(
                as_of=p.as_of.isoformat(),
                portfolio_value=_s(p.portfolio_value) or "0.00",
                invested=_s(p.invested) or "0.00",
                twr_pct=_s(p.twr_pct, 1),
                benchmark_pct=_s(p.benchmark_pct, 1),
            )
            for p in twr_res.points
        ],
        recent_events=recent,
        risk_notes=[
            RiskNoteDto(
                note_key=n.note_key,
                severity=n.severity,
                title=n.title,
                body=n.body,
                link_path=n.link_path,
                link_label=n.link_label,
            )
            for n in notes
        ],
        holdings_count=len(holdings_list),
        asset_mix=asset_mix_slices,
        market_cap_mix=[
            BreakdownSliceDto(label=s.label, value=_s(s.value) or "0.00", pct=f"{s.pct:.1f}")
            for s in lt.market_cap_allocation
        ],
        sector_mix=[
            BreakdownSliceDto(label=s.label, value=_s(s.value) or "0.00", pct=f"{s.pct:.1f}")
            for s in lt.sector_allocation[:8]
        ],
        top_holdings=top_holdings,
        top_gainers=[_map_ov_h(h) for h in gainers],
        top_losers=[_map_ov_h(h) for h in losers],
        monthly_cashflows=monthly_cfs,
        cost_unknown_count=totals.cost_unknown_count,
        cost_unknown_value=_s(totals.cost_unknown_value) if totals.cost_unknown_count else None,
        unpriced_count=totals.unpriced_count,
        xirr_excluded_count=totals.xirr_excluded_count,
        pending_bonus_note=(
            " ".join(h.pending_bonus_note for h in holdings_list if h.pending_bonus_note)
            or None
        ),
        twr_excluded_count=totals.twr_excluded_count,
        returns_left_out=[
            ReturnsLeftOutDto(
                code=code,
                label=RETURN_LEFT_OUT_LABELS[code],
                count=n,
                twr=code in TWR_LEFT_OUT_REASONS,
            )
            for code, n in totals.left_out_counts
        ],
        net_worth_quality=_quality_dto(net_quality, pan_id=ov_pid),
        day_change_quality=_quality_dto(day_quality, pan_id=ov_pid),
        invested_quality=_quality_dto(invested_quality, pan_id=ov_pid),
        gain_quality=_quality_dto(gain_quality, pan_id=ov_pid),
        xirr_quality=_quality_dto(xirr_quality, pan_id=ov_pid),
        twr_quality=_quality_dto(twr_quality, pan_id=ov_pid),
        price_dates=list(provenance["price_dates"]),
        statement_dates=dict(provenance["statement_dates"]),
        import_dates=dict(provenance["import_dates"]),
        look_through_dates=list(provenance["look_through_dates"]),
    )


@router.get("/api/data-health", response_model=DataHealthResponse, tags=["portfolio"])
def get_data_health(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
) -> DataHealthResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    payload = build_data_health(
        ledger,
        conn,
        cfg,
        pan=pan,
        pan_id=_pan_id_for(ledger, pan),
        bucket=bucket,
        family_scope="Family",
    )
    return DataHealthResponse(**payload)


@router.get("/api/holdings", response_model=list[HoldingDto], tags=["portfolio"])
def get_holdings(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
) -> list[HoldingDto]:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    rep = replay_lots(ledger)
    rows = compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)
    rec_rows = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
    staleness = _staleness_limits(conn, cfg)
    return [
        _holding_dto(
            ledger,
            h,
            replay=rep,
            reconcile_rows=rec_rows,
            pan=pan or None,
            bucket=bucket,
            staleness_days=staleness,
        )
        for h in rows
    ]


@router.get("/api/holdings/summary", response_model=HoldingsSummaryResponse, tags=["portfolio"])
def get_holdings_summary(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
) -> HoldingsSummaryResponse:
    """Quality of the Holdings ribbon totals, from the same model/table as Overview."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    rep = replay_lots(ledger)
    rows = compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)
    rec_rows = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
    staleness = _staleness_limits(conn, cfg)
    hq = {
        h.instrument_id: holding_quality(
            ledger,
            h,
            replay=rep,
            reconcile_rows=rec_rows,
            pan=pan or None,
            bucket=bucket,
            staleness_days=staleness,
        )
        for h in rows
    }
    tot = portfolio_totals(ledger, rows, pan=pan or None, bucket=bucket, replay=rep)
    mismatches = mismatch_reasons(ledger, rec_rows, pan=pan or None)
    has_events = has_scope_events(ledger, pan=pan or None, bucket=bucket)
    is_empty = not rows and not has_events and not mismatches
    parts = reasons_except(hq.values(), {UNITS_MISMATCH}) + mismatches
    pid = _pan_id_for(ledger, pan)
    return HoldingsSummaryResponse(
        invested_quality=_quality_dto(
            figure_quality(
                "invested",
                hq.values(),
                figure_known=tot.invested is not None,
                empty=is_empty,
                pan_id=pid,
            ),
            pan_id=pid,
        ),
        market_value_quality=_quality_dto(
            figure_quality(
                "net_worth",
                parts,
                figure_known=tot.net_worth is not None,
                empty=is_empty,
                pan_id=pid,
            ),
            pan_id=pid,
        ),
        gain_quality=_quality_dto(
            figure_quality(
                "unrealized_gain",
                parts,
                figure_known=tot.gain is not None,
                empty=is_empty,
                pan_id=pid,
            ),
            pan_id=pid,
        ),
    )


@router.get("/api/unmatched-sales", response_model=list[UnmatchedSaleDto], tags=["portfolio"])
def get_unmatched_sales(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
) -> list[UnmatchedSaleDto]:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    return [
        _unmatched_sale_dto(s)
        for s in compute_unmatched_sales(ledger, pan=pan or None, bucket=bucket)
    ]


@router.get("/api/holdings/{instrument_id}", response_model=HoldingDetailResponse, tags=["portfolio"])
def get_holding_detail(
    instrument_id: SqliteId,
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
) -> HoldingDetailResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    if instrument_id not in ledger.instruments:
        raise HTTPException(status_code=404, detail="Instrument not found.")
    rep = replay_lots(ledger)
    rec_rows = compute_reconcile(ledger, pan=pan or None)
    staleness = _staleness_limits(conn, cfg)
    hs = [h for h in compute_holdings(ledger, rep, pan=pan or None) if h.instrument_id == instrument_id]
    if hs:
        h = hs[0]
    else:
        sales = [
            s
            for s in compute_unmatched_sales(ledger, rep, pan=pan or None)
            if s.instrument_id == instrument_id
        ]
        left_out = returns_left_out(ledger, rep, pan=pan or None).reasons.get(instrument_id, ())
        if sales:
            h = _sold_out_holding(
                ledger, instrument_id, sales, pan=pan, left_out_reasons=left_out
            )
        elif any(
            m.instrument_id == instrument_id
            and (pan is None or m.owner_pan == pan)
            for m in rep.closed_matches
        ) or any(
            ev.instrument_id == instrument_id
            and (
                pan is None
                or (
                    (acc := ledger.accounts.get(ev.account_id)) is not None
                    and acc.owner_pan == pan
                )
            )
            for ev in ledger.events
        ):
            # Fully sold out with matched sales, or an emptied cash-ledger fund (EPF/PPF with
            # a full withdrawal): reachable so its events and tax class can still be opened.
            h = _sold_out_holding(
                ledger,
                instrument_id,
                [],
                pan=pan,
                quality_note=None,
                left_out_reasons=left_out,
            )
        else:
            raise HTTPException(
                status_code=404,
                detail="No active holding for this instrument in current scope.",
            )
    cur_px = h.latest_price
    held_ids = held_instrument_ids(rep, pan=pan or None)
    lots_out: list[LotDto] = []
    for lot in rep.open_lots:
        if lot.instrument_id != instrument_id or instrument_id not in held_ids:
            continue
        if lot.remaining_units <= ZERO:
            continue
        if pan and lot.owner_pan != pan:
            continue
        acc = ledger.accounts[lot.account_id]
        lots_out.append(
            LotDto(
                lot_id=lot.lot_id,
                account_id=lot.account_id,
                account_label=f"{acc.institution} · {acc.external_id}",
                owner_pan=lot.owner_pan,
                instrument_id=instrument_id,
                instrument_name=h.name,
                isin=h.isin,
                kind=h.kind,
                event_type=lot.event_type,
                original_units=f"{lot.original_units:.4f}",
                remaining_units=f"{lot.remaining_units:.4f}",
                **_lot_figures(
                    ledger,
                    lot,
                    h.scheme_basis,
                    cur_px,
                    price_date=h.price_date,
                    kind=h.kind,
                    price_source=h.price_source,
                    staleness_days=staleness,
                ),
            )
        )

    evs_out: list[RecentEventDto] = []
    for ev in reversed(ledger.events):
        if ev.instrument_id != instrument_id:
            continue
        ev = ledger.settlement_remainders.get(ev.id, ev)
        acc = ledger.accounts[ev.account_id]
        if pan and acc.owner_pan != pan:
            continue
        evs_out.append(
            RecentEventDto(
                id=ev.id,
                trade_date=ev.trade_date.isoformat(),
                event_type=ev.event_type,
                instrument_id=instrument_id,
                instrument_name=h.name,
                account_label=f"{acc.institution} · {acc.external_id}",
                owner_pan=acc.owner_pan,
                quantity=format_event_decimal(ev.quantity, 4),
                price=format_event_decimal(ev.price, 2),
                amount=format_event_decimal(_display_event_amount(ev), 2),
                fees=format_event_decimal(ev.fees, 2),
                source_kind=ev.source_kind,
                **_event_quality(ledger, ev),
                **_statement_fields(ev),
            )
        )

    px_hist = [
        PricePointDto(
            as_of=p.as_of.isoformat(),
            price=_s(p.price) or "0.00",
            source=p.source,
            sgb_price_estimated=p.sgb_price_estimated,
        )
        for p in ledger.prices_by_inst.get(instrument_id, [])[-120:]
    ]
    cas = _corporate_action_dtos(
        conn,
        ledger,
        instrument_id,
        pan or None,
        include_history=False,
        effects=rep.corporate_action_effects,
    )
    pending: list[PendingBonusDto] = []
    whole = corp_actions.is_whole_unit_kind(ledger.instruments[instrument_id].effective_kind)
    for due in rep.pending_bonus_credits:
        acc = ledger.accounts.get(due.account_id)
        if due.instrument_id != instrument_id or acc is None:
            continue
        if pan and acc.owner_pan != pan:
            continue
        pending.append(
            PendingBonusDto(
                account_label=f"{acc.institution} · {acc.external_id}",
                action_id=due.action_id,
                units=_units_text(due.credited_units),
                due_on=due.credited_on.isoformat(),
                note=corp_actions.pending_bonus_note(due, whole_units=whole),
                bonus_stripping_adjustment=_s(due.bonus_stripping_adjustment) or "0.00",
                bonus_stripping_note=due.bonus_stripping_note,
            )
        )
    fmv18 = ledger.nav_2018.get(instrument_id)
    prefill_dtos: list[BonusCreditPrefillDto] = []
    for prefill in statement_bonus_credit_prefills(
        ledger, rep, instrument_id=instrument_id, pan=pan or None
    ):
        prefill_dtos.append(
            BonusCreditPrefillDto(
                credit_date=prefill.credit_date.isoformat(),
                ex_date=prefill.ex_date.isoformat() if prefill.ex_date else "",
                record_date=(
                    prefill.record_date.isoformat() if prefill.record_date else None
                ),
                allotment_date=prefill.allotment_date.isoformat(),
                ratio_num=prefill.ratio_num,
                ratio_den=prefill.ratio_den,
                units=_units_text(prefill.units),
                account_labels=[
                    f"{ledger.accounts[aid].institution} · {ledger.accounts[aid].external_id}"
                    for aid in prefill.account_ids
                    if aid in ledger.accounts
                ],
            )
        )
    fmv18_source = ledger.nav_2018_source.get(instrument_id) if fmv18 is not None else None
    bonus_notes = statement_bonus_difference_notes(
        ledger, rep, pan=pan or None
    )

    return HoldingDetailResponse(
        holding=_holding_dto(
            ledger,
            h,
            replay=rep,
            reconcile_rows=rec_rows,
            pan=pan or None,
            staleness_days=staleness,
        ),
        lots=lots_out,
        events=evs_out,
        price_history=px_hist,
        corporate_actions=cas,
        pending_bonus=pending,
        bonus_credit_prefills=prefill_dtos,
        bonus_credit_notes=bonus_notes,
        fmv_2018_01_31=format_fmv_value(fmv18) if fmv18 is not None else None,
        fmv_2018_source=fmv18_source,
        fmv_2018_source_label=fmv_2018_source_label(fmv18_source),
        fmv_2018_entered_by_user=fmv18_source == FMV_USER_SOURCE,
        fmv_2018_applicable=instrument_fmv_2018_applicable(ledger, rep, instrument_id),
        fmv_2018_split=fmv_2018_split_label(ledger, instrument_id),
    )


@router.patch(
    "/api/instruments/{instrument_id}/sgb-details",
    response_model=SgbDetailsDto,
    tags=["portfolio"],
)
def patch_sgb_details(
    instrument_id: SqliteId,
    body: SgbDetailsUpdateRequest,
    request: Request,
    conn: DbDep,
) -> SgbDetailsDto:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    row = conn.execute(
        "SELECT id, kind, isin, metadata FROM instruments WHERE id = ?", (instrument_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Instrument not found.")
    if str(row["kind"]) != "sgb":
        raise HTTPException(
            status_code=400, detail="SGB issue details apply only to Sovereign Gold Bonds."
        )
    isin = str(row["isin"]).strip().upper() if row["isin"] else None
    if tranche_for_isin(isin) is not None:
        raise HTTPException(
            status_code=400,
            detail=(
                "This ISIN's issue details come from the built-in SGB table and can't be "
                "changed. The table has the issue date, maturity date, nominal issue price "
                "and coupon."
            ),
        )
    try:
        metadata = json.loads(row["metadata"] or "{}")
    except (TypeError, ValueError):
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    try:
        date_re = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)
        for field, label in (
            ("issue_date", "issue date"),
            ("maturity_date", "maturity date"),
        ):
            value = getattr(body, field)
            if value is None:
                continue
            text = str(value).strip()
            if not text:
                metadata.pop(field, None)
                continue
            if not date_re.match(text):
                raise ValueError(f"The {label} must be YYYY-MM-DD.")
            try:
                parsed_date = date.fromisoformat(text)
            except ValueError as exc:
                raise ValueError(f"The {label} must be a valid date in YYYY-MM-DD.") from exc
            metadata[field] = parsed_date.isoformat()
        for field, label in (("face_value", "face value"), ("coupon_pct", "coupon percent")):
            value = getattr(body, field)
            if value is None:
                continue
            text = str(value).strip()
            if not text:
                metadata.pop(field, None)
                continue
            parsed_dec = parse_event_decimal(label, text)
            if parsed_dec < ZERO:
                raise ValueError(f"The {label} can't be negative.")
            if field == "face_value" and parsed_dec == ZERO:
                raise ValueError("The face value must be more than 0.")
            if field == "coupon_pct" and parsed_dec > Decimal("20"):
                raise ValueError("The coupon percent can't be more than 20.")
            metadata[field] = format(parsed_dec, "f")
        issue_s = metadata.get("issue_date")
        maturity_s = metadata.get("maturity_date")
        if issue_s and maturity_s:
            if date.fromisoformat(str(issue_s)) >= date.fromisoformat(str(maturity_s)):
                raise ValueError("The issue date must be before the maturity date.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    with write_tx(conn):
        conn.execute(
            "UPDATE instruments SET metadata = ? WHERE id = ?",
            (json.dumps(metadata, sort_keys=True), instrument_id),
        )
    return _sgb_details_dto(isin, metadata)


@router.get("/api/lots", response_model=list[LotDto], tags=["portfolio"])
def get_lots(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
) -> list[LotDto]:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    rep = replay_lots(ledger)
    holdings_map = {h.instrument_id: h for h in compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)}
    staleness = _staleness_limits(conn, cfg)
    out: list[LotDto] = []
    for lot in rep.open_lots:
        if pan and lot.owner_pan != pan:
            continue
        if lot.remaining_units <= ZERO:
            continue
        h = holdings_map.get(lot.instrument_id)
        if h is None:
            continue
        acc = ledger.accounts[lot.account_id]
        out.append(
            LotDto(
                lot_id=lot.lot_id,
                account_id=lot.account_id,
                account_label=f"{acc.institution} · {acc.external_id}",
                owner_pan=lot.owner_pan,
                instrument_id=lot.instrument_id,
                instrument_name=h.name,
                isin=h.isin,
                kind=h.kind,
                event_type=lot.event_type,
                original_units=f"{lot.original_units:.4f}",
                remaining_units=f"{lot.remaining_units:.4f}",
                **_lot_figures(
                    ledger,
                    lot,
                    h.scheme_basis,
                    h.latest_price,
                    price_date=h.price_date,
                    kind=h.kind,
                    price_source=h.price_source,
                    staleness_days=staleness,
                ),
            )
        )
    # Lots with an unknown purchase date sort by the date they were recorded.
    out.sort(key=lambda r: (r.acq_date or r.recorded_on or "", r.instrument_name))
    return out


@router.get("/api/events", response_model=list[RecentEventDto], tags=["portfolio"])
def get_events(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
    limit: int = Query(default=1000, ge=1, le=5000),
) -> list[RecentEventDto]:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    out: list[RecentEventDto] = []
    for ev in reversed(ledger.events):
        ev = ledger.settlement_remainders.get(ev.id, ev)
        acc = ledger.accounts[ev.account_id]
        inst = ledger.instruments[ev.instrument_id]
        if pan and acc.owner_pan != pan:
            continue
        if not inst.matches_bucket(bucket):
            continue
        out.append(
            RecentEventDto(
                id=ev.id,
                trade_date=ev.trade_date.isoformat(),
                event_type=ev.event_type,
                instrument_id=inst.id,
                instrument_name=inst.name,
                account_label=f"{acc.institution} · {acc.external_id}",
                owner_pan=acc.owner_pan,
                quantity=format_event_decimal(ev.quantity, 4),
                price=format_event_decimal(ev.price, 2),
                amount=format_event_decimal(_display_event_amount(ev), 2),
                fees=format_event_decimal(ev.fees, 2),
                source_kind=ev.source_kind,
                **_event_quality(ledger, ev),
                **_statement_fields(ev),
            )
        )
        if len(out) >= limit:
            break
    return out


@router.patch("/api/events/{event_id}", response_model=RecentEventDto, tags=["portfolio"])
def patch_event(
    event_id: int,
    body: EventUpdateRequest,
    request: Request,
    conn: DbDep,
) -> RecentEventDto:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    ledger = load_ledger(conn)
    shown = next((ev for ev in ledger.events if ev.id == event_id), None)
    patch_quantity = body.quantity
    patch_amount = body.amount
    display_units = None
    if (
        shown is not None
        and shown.event_type == "OPENING_LOT"
        and shown.statement_units is not None
    ):
        shown_units = abs(shown.quantity)
        display_units = shown_units
        if patch_amount is not None and body.cost_known is not True:
            # The screen shows the amount for the units this balance adds. Sending that amount
            # back unchanged is a no-op, not a change to the stored full statement amount.
            try:
                sent_amt = parse_event_decimal("amount", patch_amount)
            except ValueError:
                sent_amt = None
            shown_amt = statement_display_amount(
                shown.statement_units, shown_units, shown.amount
            )
            if sent_amt is not None and sent_amt == shown_amt:
                patch_amount = None
        if (
            patch_quantity is not None
            and (body.event_type is None or body.event_type.strip().upper() == "OPENING_LOT")
        ):
            # The screen shows the units this statement balance adds. Sending that number back
            # means "unchanged": keep the stored statement balance Q so the replay still explains
            # the same units. A different added number is saved as Q = added + already explained.
            try:
                sent_qty = parse_event_decimal("quantity", patch_quantity)
            except ValueError:
                sent_qty = None
            if sent_qty is not None:
                display_units = sent_qty
                if sent_qty == shown_units:
                    patch_quantity = None
                else:
                    explained = shown.statement_explained or ZERO
                    patch_quantity = str(sent_qty + explained)
    try:
        updated = edit_event(
            conn,
            event_id,
            event_type=body.event_type,
            trade_date=body.trade_date,
            quantity=patch_quantity,
            price=body.price,
            amount=patch_amount,
            fees=body.fees,
            cost_known=body.cost_known,
            acquired_on=body.acquired_on,
            display_units=display_units,
            employee_amount=body.employee_amount,
            employer_amount=body.employer_amount,
            taxable_corpus=body.taxable_corpus,
            confirm_shortfall=body.confirm_shortfall,
        )
    except KeyError as exc:
        detail = str(exc.args[0]) if exc.args else str(exc)
        raise HTTPException(status_code=404, detail=detail) from exc
    except ShortfallRequiredError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    schedule_price_refresh_if_needed(cfg, conn)
    updated = dict(updated)
    after = load_ledger(conn)
    updated_id = int(updated["id"])
    fresh = next((ev for ev in after.events if ev.id == updated_id), None)
    source_event = after.memo.get("_source_events", {}).get(updated_id)
    ev = fresh or source_event
    if fresh is not None:
        return _event_dto(after, fresh)
    if ev is not None:
        acc = after.accounts.get(ev.account_id)
        updated["quality"] = quality_payload(
            event_quality(after, ev, pan_id=_pan_id_for(after, acc.owner_pan if acc else None)),
            pan_id=_pan_id_for(after, acc.owner_pan if acc else None),
            instrument_id=ev.instrument_id,
        )
    return RecentEventDto(**updated)


@router.delete("/api/events/{event_id}", response_model=BulkDeleteEventsResponse, tags=["portfolio"])
def remove_single_event(
    event_id: int,
    request: Request,
    conn: DbDep,
    confirm_shortfall: bool = Query(default=False),
    body: DeleteEventRequest | None = None,
) -> BulkDeleteEventsResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    confirm = bool(
        (body.confirm_shortfall if body is not None else False) or confirm_shortfall
    )
    try:
        cnt = delete_events(conn, [event_id], confirm_shortfall=confirm)
    except ShortfallRequiredError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    if cnt == 0:
        raise HTTPException(status_code=404, detail=f"Active event #{event_id} not found.")
    return BulkDeleteEventsResponse(reversed_events=cnt)


@router.post("/api/events/bulk-delete", response_model=BulkDeleteEventsResponse, tags=["portfolio"])
def bulk_remove_events(
    body: BulkDeleteEventsRequest,
    request: Request,
    conn: DbDep,
) -> BulkDeleteEventsResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        cnt = delete_events(
            conn,
            body.event_ids,
            reason=body.reason,
            confirm_shortfall=body.confirm_shortfall,
        )
    except ShortfallRequiredError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    return BulkDeleteEventsResponse(reversed_events=cnt)


@router.post(
    "/api/instruments/{instrument_id}/remove",
    response_model=RemoveInstrumentResponse,
    tags=["portfolio"],
)
def remove_instrument(
    instrument_id: SqliteId,
    body: RemoveInstrumentRequest,
    request: Request,
    conn: DbDep,
) -> RemoveInstrumentResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        res = remove_instrument_events(
            conn,
            instrument_id,
            pan=body.pan,
            ignore_future_imports=body.ignore_future_imports,
            clear_snapshots=body.clear_snapshots,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return RemoveInstrumentResponse(**res)


@actions_router.post("/api/manual-events", tags=["portfolio"])
def add_manual_event(body: ManualEventRequest, request: Request, conn: DbDep) -> dict:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    now = datetime.now(UTC).isoformat()
    pan = body.pan.strip().upper()
    if not _PAN_RE.match(pan):
        raise HTTPException(status_code=400, detail="PAN must match format ABCDE1234F.")
    kind = body.kind.strip().lower()
    if kind not in _ALLOWED_MANUAL_KINDS:
        raise HTTPException(status_code=400, detail=f"Unsupported instrument kind '{body.kind}'.")
    ev_type = body.event_type.strip().upper()
    if ev_type not in _ALLOWED_MANUAL_EVENTS:
        raise HTTPException(status_code=400, detail=f"Unsupported event_type '{body.event_type}'.")
    inst_name = body.name.strip()
    if not inst_name:
        raise HTTPException(status_code=400, detail="Instrument name is required.")
    try:
        trade_d = parse_event_date(body.trade_date)
        qty_d = parse_event_decimal("quantity", body.quantity)
        px_d = parse_event_decimal("price", body.price)
        amt_d = parse_event_decimal("amount", body.amount)
        fees_d = parse_event_decimal("fees", body.fees.strip() or "0")
        validate_event_values(ev_type, qty_d, px_d, amt_d)
        epf_detail = validate_epf_amounts(
            event_type=ev_type,
            instrument_kind=kind,
            total=amt_d,
            employee_amount=body.employee_amount,
            employer_amount=body.employer_amount,
        )
        epf_detail.update(
            validate_epf_opening_balance(
                event_type=ev_type,
                instrument_kind=kind,
                total=amt_d,
                trade_date=trade_d,
                taxable_corpus=body.taxable_corpus,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    ext_id = body.account_external_id or f"MANUAL-{pan[-4:]}"
    acc_kind = "fixed_income" if kind in ("epf", "ppf", "custom") else "demat"

    try:
        with write_tx(conn):
            if conn.execute("SELECT 1 FROM pans WHERE pan = ?", (pan,)).fetchone() is None:
                is_first = conn.execute("SELECT count(*) FROM pans").fetchone()[0] == 0
                conn.execute(
                    "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
                    (pan, f"Member {pan[-4:]}", 1 if is_first else 0, now),
                )
            acc = conn.execute(
                "SELECT id FROM accounts WHERE kind = ? AND institution = ? AND external_id = ? AND status = 'active'",
                (acc_kind, body.account_institution, ext_id),
            ).fetchone()
            if acc is None:
                acc_id = int(
                    conn.execute(
                        """
                        INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, owner_confirmed_at, status, created_at)
                        VALUES (?, ?, ?, ?, 'single', ?, 'active', ?)
                        """,
                        (acc_kind, body.account_institution, ext_id, pan, now, now),
                    ).lastrowid
                )
            else:
                acc_id = int(acc["id"])

            inst = None
            if body.isin:
                inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (body.isin.upper(),)).fetchone()
            if inst is None and body.ticker:
                inst = conn.execute(
                    "SELECT id FROM instruments WHERE ticker = ? AND kind = ?",
                    (body.ticker.upper(), kind),
                ).fetchone()
            if inst is None and not body.isin and not body.ticker:
                # Manual EPF/PPF/custom entries have no ISIN or ticker; reuse the same
                # unnamed-identifier instrument by kind and name so later contributions and
                # interest land on the same fund.
                inst = conn.execute(
                    "SELECT id FROM instruments WHERE kind = ? AND lower(name) = lower(?) "
                    "AND isin IS NULL AND ticker IS NULL",
                    (kind, inst_name),
                ).fetchone()
            if inst is None:
                inst_id = int(
                    conn.execute(
                        """
                        INSERT INTO instruments (kind, isin, ticker, exchange, name, currency)
                        VALUES (?, ?, ?, ?, ?, 'INR')
                        """,
                        (
                            kind,
                            body.isin.upper() if body.isin else None,
                            body.ticker.upper() if body.ticker else None,
                            "NSE" if kind in ("equity", "etf", "sgb") else None,
                            inst_name,
                        ),
                    ).lastrowid
                )
            else:
                inst_id = int(inst["id"])

            before_unmatched: dict[tuple[int, int, date], Decimal] | None = (
                None if body.confirm_shortfall else unmatched_units_by_key(conn, [inst_id])
            )
            ev_id = insert_manual_event(
                conn,
                account_id=acc_id,
                instrument_id=inst_id,
                event_type=ev_type,
                trade_date=trade_d,
                quantity=qty_d,
                price=px_d,
                amount=amt_d,
                fees=fees_d,
                now=now,
                detail=epf_detail,
            )
            if before_unmatched is not None:
                check_new_shortfalls(conn, [inst_id], before_unmatched)
    except ShortfallRequiredError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    schedule_price_refresh_if_needed(cfg, conn)
    return {"event_id": ev_id, "instrument_id": inst_id, "account_id": acc_id}


@actions_router.get("/api/corporate-actions", response_model=list[CorporateActionDto], tags=["portfolio"])
def list_corporate_actions(
    request: Request,
    conn: DbDep,
    instrument_id: SqliteId,
    include_history: bool = Query(default=False),
    pan_id: str | None = Query(default=None),
) -> list[CorporateActionDto]:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    if instrument_id not in ledger.instruments:
        raise HTTPException(status_code=404, detail="Instrument not found.")
    return _corporate_action_dtos(
        conn,
        ledger,
        instrument_id,
        pan or None,
        include_history=include_history,
        effects=corp_actions.effects_for_instrument(ledger, instrument_id),
    )


@actions_router.post("/api/corporate-actions", response_model=CorporateActionSavedResponse, tags=["portfolio"])
def add_corporate_action(
    body: CorporateActionRequest, request: Request, conn: DbDep
) -> CorporateActionSavedResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    draft = _draft_from(body)
    try:
        new_id = corp_actions.create_action(conn, draft)
    except corp_actions.CorporateActionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except corp_actions.CorporateActionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except corp_actions.CorporateActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return CorporateActionSavedResponse(id=new_id, status="saved")


@actions_router.put(
    "/api/corporate-actions/{action_id}",
    response_model=CorporateActionSavedResponse,
    tags=["portfolio"],
)
def update_corporate_action(
    action_id: SqliteId, body: CorporateActionUpdateRequest, request: Request, conn: DbDep
) -> CorporateActionSavedResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    row = conn.execute("SELECT * FROM corporate_actions WHERE id = ?", (action_id,)).fetchone()
    if row is None or row["retired_at"] is not None:
        raise HTTPException(status_code=404, detail=f"Corporate action #{action_id} not found.")
    draft = _draft_from(
        CorporateActionRequest(
            instrument_id=row["instrument_id"],
            action_kind=row["action_kind"],
            **body.model_dump(),
        )
    )
    try:
        new_id = corp_actions.edit_action(conn, action_id, draft)
    except corp_actions.CorporateActionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except corp_actions.CorporateActionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except corp_actions.CorporateActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return CorporateActionSavedResponse(id=new_id, status="saved")


@actions_router.delete(
    "/api/corporate-actions/{action_id}",
    response_model=CorporateActionSavedResponse,
    tags=["portfolio"],
)
def remove_corporate_action(
    action_id: SqliteId, request: Request, conn: DbDep
) -> CorporateActionSavedResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        corp_actions.delete_action(conn, action_id)
    except corp_actions.CorporateActionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except corp_actions.CorporateActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return CorporateActionSavedResponse(id=action_id, status="deleted")


@actions_router.post(
    "/api/corporate-actions/preview",
    response_model=CorporateActionPreviewResponse,
    tags=["portfolio"],
)
def preview_corporate_action(
    body: CorporateActionPreviewRequest,
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
) -> CorporateActionPreviewResponse:
    """Units and average cost per account before and after, by the same replay that saving uses."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    draft = _draft_from(body)
    try:
        corp_actions.require_events(conn, draft.instrument_id)
        if body.replaces_id is not None:
            old = conn.execute(
                "SELECT instrument_id, action_kind FROM corporate_actions "
                "WHERE id = ? AND retired_at IS NULL",
                (body.replaces_id,),
            ).fetchone()
            if old is None:
                raise corp_actions.CorporateActionNotFound(f"Corporate action #{body.replaces_id} not found.")
            if (old["instrument_id"], old["action_kind"]) != (draft.instrument_id, draft.action_kind):
                raise corp_actions.CorporateActionError("An action's kind and instrument cannot be changed.")
        corp_actions.check_no_clash(conn, draft, ignoring_id=body.replaces_id)
        result = corp_actions.preview_action(
            ledger_cache.get(),
            instrument_id=draft.instrument_id,
            draft=draft,
            replacing_id=body.replaces_id,
            pan=pan or None,
        )
    except corp_actions.CorporateActionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except corp_actions.CorporateActionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except corp_actions.CorporateActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _preview_dto(result)


@actions_router.get(
    "/api/corporate-actions/{action_id}/delete-preview",
    response_model=CorporateActionPreviewResponse,
    tags=["portfolio"],
)
def preview_corporate_action_delete(
    action_id: SqliteId,
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
) -> CorporateActionPreviewResponse:
    """What the holdings look like before and after deleting the action. Writes nothing."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    row = conn.execute(
        "SELECT instrument_id FROM corporate_actions WHERE id = ? AND retired_at IS NULL",
        (action_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Corporate action #{action_id} not found.")
    try:
        result = corp_actions.preview_action(
            ledger_cache.get(),
            instrument_id=int(row["instrument_id"]),
            draft=None,
            replacing_id=action_id,
            pan=pan or None,
        )
    except corp_actions.CorporateActionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except corp_actions.CorporateActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _preview_dto(result)


@notes_router.post("/api/notes/{note_key:path}/dismiss", tags=["portfolio"])
def dismiss_note(note_key: str, body: NoteActionRequest, request: Request, conn: DbDep) -> dict:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    _validate_note_key(conn, note_key)
    if body.action not in ("dismiss", "snooze"):
        raise HTTPException(status_code=400, detail="action must be 'dismiss' or 'snooze'.")
    if body.action == "snooze" and (body.snooze_days < 1 or body.snooze_days > 3650):
        raise HTTPException(status_code=400, detail="snooze_days must be between 1 and 3650.")
    now = datetime.now(UTC).isoformat()
    until = (
        (today_ist() + timedelta(days=body.snooze_days)).isoformat()
        if body.action == "snooze"
        else None
    )
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO dismissed_notes (note_key, action, until_date, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(note_key) DO UPDATE SET
                action = excluded.action,
                until_date = excluded.until_date,
                updated_at = excluded.updated_at
            """,
            (note_key, body.action, until, now),
        )
    return {"note_key": note_key, "action": body.action, "until_date": until}


@search_router.get("/api/instruments/search", response_model=list[InstrumentSearchDto], tags=["portfolio"])
def search_instruments(
    request: Request,
    conn: DbDep,
    q: str = Query(default="", max_length=100),
) -> list[InstrumentSearchDto]:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)

    def _search_price(r: sqlite3.Row) -> str | None:
        if r["latest_price"] is None:
            return None
        price = Decimal(r["latest_price"])
        if r["kind"] == "sgb":
            # The same clean price the holding shows, without the accrued coupon (#22).
            cleaned, _estimated = clean_sgb_exchange_prices(
                r["isin"],
                json.loads(r["metadata"] or "{}"),
                [(date.fromisoformat(r["price_as_of"]), r["price_source"], price, None)],
            )
            price = cleaned[0][0]
        return str(price)

    like = f"%{q.strip()}%"
    rows = conn.execute(
        """
        SELECT i.id, i.kind, i.isin, i.amfi_code, i.ticker, i.exchange, i.name, i.plan_type,
               i.category, i.sub_category, i.metadata,
               p.price AS latest_price, p.as_of AS price_as_of, p.source AS price_source
        FROM instruments i
        LEFT JOIN prices p ON p.rowid = (
            SELECT q.rowid FROM prices q
            WHERE q.instrument_id = i.id
            ORDER BY q.as_of DESC LIMIT 1
        )
        WHERE i.kind != 'benchmark'
          AND (? = '%%' OR i.name LIKE ? OR i.isin LIKE ? OR i.ticker LIKE ? OR i.amfi_code LIKE ?)
        ORDER BY (CASE WHEN latest_price IS NOT NULL THEN 0 ELSE 1 END), i.name ASC
        LIMIT 25
        """,
        (like, like, like, like, like),
    ).fetchall()
    return [
        InstrumentSearchDto(
            id=int(r["id"]),
            kind=(
                "etf"
                if is_etf_instrument(
                    kind=r["kind"],
                    name=r["name"],
                    ticker=r["ticker"],
                    category=r["category"],
                    sub_category=r["sub_category"],
                    isin=r["isin"],
                )
                else r["kind"]
            ),
            isin=r["isin"],
            amfi_code=r["amfi_code"],
            ticker=r["ticker"],
            exchange=r["exchange"],
            name=r["name"],
            plan_type=r["plan_type"],
            latest_price=_search_price(r),
        )
        for r in rows
    ]
