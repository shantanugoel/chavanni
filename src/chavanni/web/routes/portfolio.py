"""Portfolio, holdings, events and instrument routes."""

from __future__ import annotations

import contextlib
import dataclasses
import json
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

from chavanni.core.account_labels import account_label as format_account_label
from chavanni.core.analytics.data_health import backup_state_stamp, build_data_health
from chavanni.core.analytics.overview import compute_overview, freshness_chips
from chavanni.core.analytics.returns import (
    portfolio_totals,
    returns_left_out,
)
from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.accounts import normalize_account_name
from chavanni.core.ingest.instrument_kind import kind_for_isin
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ledger import corporate_actions as corp_actions
from chavanni.core.ledger.account_links import broker_link_fields
from chavanni.core.ledger.cash import (
    FIXED_DEPOSIT_KIND,
    is_summary_deposit,
    validate_fixed_deposit_event,
)
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    compute_unmatched_sales,
    has_scope_events,
    held_instrument_ids,
    indian_fy,
    load_ledger,
)
from chavanni.core.ledger.fixed_deposits import (
    create_deposit,
    deposit_for_account,
    deposit_terms,
    earliest_deposit_date,
    ensure_deposit_tracking,
    find_deposit,
    fixed_deposit_terms,
    masked_reference,
    set_deposit_terms,
    validate_maturity_date,
)
from chavanni.core.ledger.fmv_2018 import USER_SOURCE as FMV_USER_SOURCE
from chavanni.core.ledger.fmv_2018 import (
    fmv_2018_source_label,
    format_fmv_value,
)
from chavanni.core.ledger.isin_history import (
    clean_isin,
    instrument_group_ids,
    isin_map,
    resolve_isin_row,
    valid_isin_check_digit,
    valid_isin_format,
)
from chavanni.core.ledger.models import (
    ZERO,
    Ledger,
    LedgerEvent,
    effective_instrument_kind,
)
from chavanni.core.ledger.mutations import (
    QUANTITY_REQUIRED_EVENT_TYPES,
    ShortfallRequiredError,
    check_new_shortfalls,
    custom_valuation_price,
    edit_event,
    format_event_decimal,
    insert_manual_event,
    parse_event_date,
    parse_event_decimal,
    remove_instrument_events,
    unmatched_units_by_key,
    validate_custom_amount_present,
    validate_custom_event,
    validate_epf_amounts,
    validate_epf_opening_balance,
    validate_event_values,
)
from chavanni.core.ledger.quality import (
    UNITS_MISMATCH,
    event_quality,
    event_reason_breakdowns,
    figure_quality,
    fmv_2018_split_label,
    holding_quality,
    instrument_fmv_2018_applicable,
    mismatch_reasons,
    quality_payload,
    reasons_except,
    statement_display_amount,
)
from chavanni.core.ledger.save_keys import (
    SAVE_GONE_MESSAGE,
    SaveKeyConflict,
    SaveKeyGone,
    clean_save_key,
    find_action_row,
    find_event_rows,
    fingerprint_request_body,
    require_event_rows_active,
    with_save_meta,
)
from chavanni.core.log_redaction import redact_text
from chavanni.core.secrets import mask_pran
from chavanni.core.settings import effective_staleness_days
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
    _corporate_action_dtos,
    _event_dto,
    _holding_dto,
    _lot_figures,
    _pan_id_for,
    _preview_dto,
    _quality_dto,
    _s,
    _scope_pan,
    _sgb_details_dto,
    _sold_out_holding,
    _staleness_limits,
    _units_text,
    _unmatched_sale_dto,
    _validate_note_key,
    freshness_chip_dtos,
    overview_response,
)
from chavanni.web.routes.common import (
    DbDep,
    get_config,
    get_ledger_cache,
    schedule_price_refresh_if_needed,
    table_stamp,
)
from chavanni.web.schemas import (
    AccountDto,
    BonusCreditPrefillDto,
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
    FixedDepositChangeResponse,
    FixedDepositDto,
    FixedDepositTermsRequest,
    HoldingDetailResponse,
    HoldingDto,
    HoldingsSummaryResponse,
    InstrumentSearchDto,
    LotDto,
    ManualEventRequest,
    ManualPriceRequest,
    ManualPriceResponse,
    MetaResponse,
    NoteActionRequest,
    OverviewResponse,
    PanDto,
    PendingBonusDto,
    PricePointDto,
    RecentEventDto,
    RemoveInstrumentRequest,
    RemoveInstrumentResponse,
    SgbDetailsDto,
    SgbDetailsUpdateRequest,
    SqliteId,
    UnmatchedSaleDto,
    _check_sqlite_id,
)

router = APIRouter()
actions_router = APIRouter()
notes_router = APIRouter()
search_router = APIRouter()

_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_ALLOWED_MANUAL_KINDS = frozenset(
    {"equity", "etf", "mutual_fund", "sgb", "epf", "ppf", "custom", "nps", FIXED_DEPOSIT_KIND}
)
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
        "SWITCH_IN_MERGER",
        "SEGREGATION",
        "VALUATION",
    }
)


def _effective_kind_for_row(row: sqlite3.Row) -> str:
    """The instrument's effective kind from a full instrument row (stored kind + identifiers)."""
    return effective_instrument_kind(
        kind=str(row["kind"]),
        isin=clean_isin(row["isin"]) if row["isin"] else None,
        ticker=str(row["ticker"]) if row["ticker"] else None,
        name=str(row["name"]),
        category=str(row["category"]) if row["category"] else None,
        sub_category=str(row["sub_category"]) if row["sub_category"] else None,
        metadata=json.loads(row["metadata"] or "{}"),
    )


def _find_instrument_by_ticker(
    conn: sqlite3.Connection, ticker: str, kind: str, *, currency: str = "INR"
) -> sqlite3.Row | None:
    """Find an existing instrument by ticker, using effective kind for reclassified rows.

    Callers only use this when no ISIN was supplied (or the ISIN did not resolve): reusing a
    ticker match with a different ISIN would record the entry against the wrong holding.
    """
    clean_ccy = str(currency or "INR").strip().upper() or "INR"
    direct = conn.execute(
        "SELECT * FROM instruments WHERE ticker = ? AND kind = ? "
        "AND upper(trim(coalesce(currency, 'INR'))) = ? ORDER BY id LIMIT 1",
        (ticker, kind, clean_ccy),
    ).fetchone()
    if direct is not None:
        return direct
    candidates = conn.execute(
        "SELECT * FROM instruments WHERE ticker = ? AND kind != 'benchmark' "
        "AND upper(trim(coalesce(currency, 'INR'))) = ? ORDER BY id",
        (ticker, clean_ccy),
    ).fetchall()
    return next((row for row in candidates if _effective_kind_for_row(row) == kind), None)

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
            new_cost_pct=body.new_cost_pct,
            new_instrument_id=body.new_instrument_id,
            new_isin=body.new_isin,
            new_name=body.new_name,
            cash_consideration=body.cash_consideration,
            other_consideration=body.other_consideration,
            consideration=body.consideration,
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
            label=redact_text(str(r["label"])),
            is_primary=bool(r["is_primary"]),
        )
        for r in conn.execute("SELECT * FROM pans ORDER BY is_primary DESC, label ASC")
    ]
    from chavanni.core.ledger.account_links import account_links, account_role
    from chavanni.core.log_redaction import register_known_pran

    ledger_cache = get_ledger_cache(request)
    ledger = ledger_cache.get()
    links = account_links(ledger)
    account_rows = conn.execute(
        "SELECT * FROM accounts WHERE status = 'active' ORDER BY institution, external_id"
    ).fetchall()
    for r in account_rows:
        if r["kind"] == "nps":
            register_known_pran(r["external_id"])
    accounts = []
    for r in account_rows:
        account_id = int(r["id"])
        model = ledger.accounts.get(account_id)
        broker = model is not None and account_role(model) == "broker"
        link_fields = (
            broker_link_fields(ledger, links, account_id)
            if broker
            else {"stored_link_outside_demat": False}
        )
        accounts.append(
            AccountDto(
                id=r["id"],
                kind=r["kind"],
                institution=r["institution"],
                external_id=(
                    mask_pran(r["external_id"]) if r["kind"] == "nps" else r["external_id"]
                ),
                owner_pan=r["owner_pan"],
                status=r["status"],
                **link_fields,
            )
        )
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
    controller = request.app.state.data_mode
    from chavanni.core.alerts import alerts_status
    from chavanni.core.extensions.plugins import plugins_version
    from chavanni.core.review_queue import queue_status

    pending_review_count, review_queue_version = queue_status(conn)
    active_alert_count, other_alert_count, alerts_version = alerts_status(conn)
    plugins_ver = plugins_version(conn)
    return MetaResponse(
        pans=pans,
        accounts=accounts,
        available_fys=fys,
        current_fy=cur_fy,
        as_of=today.isoformat(),
        data_mode=controller.current_mode(),
        corporate_action_allotment_lead_days=corp_actions.MAX_ALLOTMENT_LEAD_DAYS,
        ledger_version=ledger_cache.version(),
        pending_review_count=pending_review_count,
        review_queue_version=review_queue_version,
        active_alert_count=active_alert_count,
        other_alert_count=other_alert_count,
        alerts_version=alerts_version,
        plugins_version=plugins_ver,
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
    def key_fn():
        return (
            "overview",
            pan,
            bucket,
            period,
            today.isoformat(),
            table_stamp(conn, ("app_settings", "dismissed_notes", "job_runs")),
            tuple(sorted(cfg.staleness_days.items())),
        )

    key = key_fn()
    data = ledger_cache.derived(
        ledger,
        key,
        lambda: compute_overview(
            ledger,
            conn,
            cfg,
            pan=pan,
            bucket=bucket,
            period=period,
            today=today,
            replay=ledger_cache.replay(ledger),
        ),
        key_check=key_fn,
    )
    resp = overview_response(data, ledger, replay=ledger_cache.replay(ledger))
    if pan is None and bucket == "all":
        from chavanni.core.extensions.plugins import (
            load_overview_plugin_cards,
            outdated_plugin_ids,
            plugins_version,
        )
        from chavanni.web.schemas import OverviewPluginCardDto

        ledger_version = ledger_cache.version()
        outdated = outdated_plugin_ids(conn, ledger_version)
        resp.plugins_refresh_token = (
            f"{ledger_version}:{plugins_version(conn)}" if outdated else None
        )
        resp.plugin_cards = [
            OverviewPluginCardDto.model_validate(item)
            for item in load_overview_plugin_cards(conn, outdated=outdated)
        ]
    return resp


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
    today = today_ist()
    ledger = ledger_cache.get(today)
    pan_id_value = _pan_id_for(ledger, pan)
    def key_fn():
        return (
            "data-health",
            pan,
            bucket,
            today.isoformat(),
            table_stamp(
                conn,
                (
                    "app_settings",
                    "job_runs",
                    "price_feed_candidates",
                    "candidate_instruments",
                    "mcp_tokens",
                    "connected_app_runs",
                    "plugin_state",
                ),
            ),
            backup_state_stamp(conn, cfg),
            tuple(sorted(cfg.staleness_days.items())),
        )

    key = key_fn()
    def build() -> dict[str, object]:
        health = build_data_health(
            ledger,
            conn,
            cfg,
            pan=pan,
            pan_id=pan_id_value,
            bucket=bucket,
            family_scope="Family",
            today=today,
            replay=ledger_cache.replay(ledger),
            include_token_warnings=True,
        )
        # Added here and not in the shared payload: a connected app limited to one person must not
        # learn when the rest of the family last imported.
        health["freshness_chips"] = freshness_chip_dtos(
            freshness_chips(
                ledger, conn, today=today, staleness=effective_staleness_days(conn, cfg)
            )
        )
        return health

    payload = ledger_cache.derived(
        ledger,
        key,
        build,
        key_check=key_fn,
    )
    return DataHealthResponse(**payload)


def _scope_holdings(ledger_cache, ledger, pan: str | None, bucket: str):
    """Share the core holdings calculation across holdings, lots and summary on one snapshot."""
    pan_key = pan or None
    bucket_key = bucket or "all"
    key = ("holdings-core", pan_key, bucket_key)
    return ledger_cache.derived(
        ledger,
        key,
        lambda: compute_holdings(
            ledger,
            ledger_cache.replay(ledger),
            pan=pan_key,
            bucket=bucket_key,
        ),
    )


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
    ledger, native_ledger = ledger_cache.get_with_native()
    staleness = _staleness_limits(conn, cfg)

    def key_check():
        return ("holdings", pan, bucket, tuple(sorted(_staleness_limits(conn, cfg).items())))

    key = ("holdings", pan, bucket, tuple(sorted(staleness.items())))

    def build() -> list[HoldingDto]:
        from chavanni.core.ledger.engine import foreign_holding_breakdowns

        rep = ledger_cache.replay(ledger)
        rows = _scope_holdings(ledger_cache, ledger, pan, bucket)
        native_rep = ledger_cache.replay(native_ledger) if native_ledger is not None else None
        foreign_map = foreign_holding_breakdowns(
            ledger,
            native_ledger,
            rows,
            native_replay=native_rep,
            pan=pan or None,
            bucket=bucket,
        )
        rec_rows = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
        left_out = returns_left_out(ledger, rep, pan=pan or None, bucket=bucket) if rows else None
        breakdowns = (
            event_reason_breakdowns(
                ledger, rep, pan=pan or None, bucket=bucket, left_out=left_out
            )
            if rows
            else None
        )
        return [
            _holding_dto(
                ledger,
                h,
                replay=rep,
                reconcile_rows=rec_rows,
                pan=pan or None,
                bucket=bucket,
                staleness_days=staleness,
                left_out=left_out,
                event_breakdown_map=breakdowns,
                foreign_breakdown=foreign_map.get(h.instrument_id),
            )
            for h in rows
        ]

    return ledger_cache.derived(ledger, key, build, key_check=key_check)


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
    staleness = _staleness_limits(conn, cfg)

    def key_check():
        return (
            "holdings-summary",
            pan,
            bucket,
            tuple(sorted(_staleness_limits(conn, cfg).items())),
        )

    key = ("holdings-summary", pan, bucket, tuple(sorted(staleness.items())))

    def build() -> HoldingsSummaryResponse:
        rep = ledger_cache.replay(ledger)
        rows = _scope_holdings(ledger_cache, ledger, pan, bucket)
        rec_rows = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
        left_out = returns_left_out(ledger, rep, pan=pan or None, bucket=bucket) if rows else None
        breakdowns = (
            event_reason_breakdowns(
                ledger, rep, pan=pan or None, bucket=bucket, left_out=left_out
            )
            if rows
            else None
        )
        hq = {
            h.instrument_id: holding_quality(
                ledger,
                h,
                replay=rep,
                reconcile_rows=rec_rows,
                pan=pan or None,
                bucket=bucket,
                staleness_days=staleness,
                left_out=left_out,
                event_breakdown_map=breakdowns,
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
            ledger_event_count=len(_events_in_scope(ledger, pan, bucket)),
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

    return ledger_cache.derived(ledger, key, build, key_check=key_check)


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
    key = ("unmatched-sales", pan, bucket)
    return ledger_cache.derived(
        ledger,
        key,
        lambda: [
            _unmatched_sale_dto(s)
            for s in compute_unmatched_sales(
                ledger,
                ledger_cache.replay(ledger),
                pan=pan or None,
                bucket=bucket,
            )
        ],
    )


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
    ledger, native_ledger = ledger_cache.get_with_native()
    if instrument_id not in ledger.instruments:
        raise HTTPException(status_code=404, detail="Instrument not found.")
    staleness = _staleness_limits(conn, cfg)

    def key_check():
        return (
            "holding-detail",
            pan,
            instrument_id,
            tuple(sorted(_staleness_limits(conn, cfg).items())),
        )

    key = (
        "holding-detail",
        pan,
        instrument_id,
        tuple(sorted(staleness.items())),
    )

    def build() -> HoldingDetailResponse:
        rep = ledger_cache.replay(ledger)
        rec_rows = compute_reconcile(ledger, pan=pan or None)
        hs = [
            h
            for h in _scope_holdings(ledger_cache, ledger, pan, "all")
            if h.instrument_id == instrument_id
        ]
        if hs:
            h = hs[0]
        else:
            sales = [
                s
                for s in compute_unmatched_sales(ledger, rep, pan=pan or None)
                if s.instrument_id == instrument_id
            ]
            left_out = returns_left_out(
                ledger, rep, pan=pan or None, instrument_id=instrument_id
            ).reasons.get(instrument_id, ())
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
                for ev in ledger.listed_events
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
                    account_label=format_account_label(acc.institution, acc.external_id, acc.kind),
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
        for ev in reversed(ledger.listed_events):
            if ev.instrument_id != instrument_id:
                continue
            ev = ledger.settlement_remainders.get(ev.id, ev)
            acc = ledger.accounts[ev.account_id]
            if pan and acc.owner_pan != pan:
                continue
            evs_out.append(_event_dto(ledger, ev, replay=rep))

        px_hist: list[PricePointDto] = []
        for p in ledger.prices_by_inst.get(instrument_id, [])[-120:]:
            px_val = p.price
            p_ccy = (p.currency or "INR").strip().upper() or "INR"
            if p_ccy != "INR":
                fx = (
                    ledger.fx_store.lookup(p_ccy, p.as_of)
                    if ledger.fx_store is not None
                    else None
                )
                if fx is None:
                    continue
                px_val = p.price * fx.rate
            px_hist.append(
                PricePointDto(
                    as_of=p.as_of.isoformat(),
                    price=_s(px_val) or "0.00",
                    source=p.source,
                    sgb_price_estimated=p.sgb_price_estimated,
                )
            )
        cas = _corporate_action_dtos(
            conn,
            ledger,
            instrument_id,
            pan or None,
            include_history=False,
            effects=rep.corporate_action_effects,
        )
        pending: list[PendingBonusDto] = []
        inst_obj = ledger.instruments[instrument_id]
        whole = corp_actions.is_whole_unit_kind(inst_obj.effective_kind, inst_obj.currency)
        for due in rep.pending_bonus_credits:
            acc = ledger.accounts.get(due.account_id)
            if due.instrument_id != instrument_id or acc is None:
                continue
            if pan and acc.owner_pan != pan:
                continue
            pending.append(
                PendingBonusDto(
                    account_label=format_account_label(acc.institution, acc.external_id, acc.kind),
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
                        format_account_label(ledger.accounts[aid].institution, ledger.accounts[aid].external_id, ledger.accounts[aid].kind)
                        for aid in prefill.account_ids
                        if aid in ledger.accounts
                    ],
                )
            )
        fmv18_source = ledger.nav_2018_source.get(instrument_id) if fmv18 is not None else None
        # Only this holding's own bonuses: without an action the notes cover every share.
        bonus_notes = [
            note
            for ca in ledger.corporate_actions.get(instrument_id, ())
            if ca.action_kind == "BONUS"
            for note in statement_bonus_difference_notes(
                ledger, rep, action_id=ca.id, pan=pan or None
            )
        ]
        reconcile_ca_hint = next(
            (
                r.corporate_action_hint
                for r in rec_rows
                if r.instrument_id == instrument_id and r.corporate_action_hint
            ),
            None,
        )

        from chavanni.core.tax.foreign import foreign_company_share_status
        from chavanni.core.tax.fund_class import (
            indian_listed_answer,
            instrument_listing_status,
        )

        inst_obj = ledger.instruments.get(instrument_id)
        foreign_bd = None
        if (
            inst_obj is not None
            and (inst_obj.currency or "INR").strip().upper() != "INR"
            and h.units > ZERO
            and native_ledger is not None
        ):
            from chavanni.core.ledger.engine import foreign_holding_breakdowns

            native_rep = ledger_cache.replay(native_ledger)
            foreign_bd = foreign_holding_breakdowns(
                ledger,
                native_ledger,
                [h],
                native_replay=native_rep,
                pan=pan or None,
                bucket="all",
            ).get(instrument_id)
        return HoldingDetailResponse(
            holding=_holding_dto(
                ledger,
                h,
                replay=rep,
                reconcile_rows=rec_rows,
                pan=pan or None,
                staleness_days=staleness,
                foreign_breakdown=foreign_bd,
            ),
            listing_status=(
                instrument_listing_status(inst_obj) if inst_obj is not None else "not_applicable"
            ),
            indian_listed=(
                indian_listed_answer(inst_obj.metadata) if inst_obj is not None else None
            ),
            foreign_company_share=foreign_company_share_status(ledger, inst_obj),
            fixed_deposits=_fixed_deposit_details(ledger, rep, instrument_id, pan),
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
            reconcile_corporate_action_hint=reconcile_ca_hint,
        )

    return ledger_cache.derived(ledger, key, build, key_check=key_check)


def _fixed_deposit_details(ledger, replay, instrument_id: int, pan: str | None) -> list[FixedDepositDto]:
    instrument = ledger.instruments[instrument_id]
    if instrument.kind != FIXED_DEPOSIT_KIND:
        return []
    identity = deposit_terms(instrument.metadata)
    summary = is_summary_deposit(instrument.kind, instrument.metadata)
    withdrawals: dict[int, Decimal] = {}
    for ev in ledger.listed_events:
        if ev.instrument_id != instrument_id:
            continue
        if ev.event_type == "WITHDRAWAL":
            withdrawals[ev.account_id] = withdrawals.get(ev.account_id, ZERO) + ev.amount
    rows: list[FixedDepositDto] = []
    for (account_id, iid), state in replay.cash_balances.items():
        acc = ledger.accounts.get(account_id)
        if iid != instrument_id or acc is None or (pan and acc.owner_pan != pan):
            continue
        terms = state.fd_summary_terms if summary else identity
        rows.append(FixedDepositDto(
            account_id=account_id,
            account_label=format_account_label(acc.institution, acc.external_id, acc.kind),
            reference_masked=masked_reference(identity.get("reference", "")),
            rate_pct=terms.get("rate_pct"),
            maturity_date=terms.get("maturity_date"),
            principal=(
                format_event_decimal(state.total_contributions, 2)
                if not summary and state.total_contributions else None
            ),
            interest_credited=None if summary else format_event_decimal(state.taxable_interest, 2),
            withdrawals=None if summary else format_event_decimal(withdrawals.get(account_id, ZERO), 2),
            balance=format_event_decimal(state.balance, 2),
            tracking="summary" if summary else "detailed",
            as_of=state.valuation_date.isoformat() if summary and state.valuation_date else None,
            opening_date=terms.get("opening_date"),
            reported_principal=terms.get("principal"),
            projected_maturity_value=terms.get("projected_maturity_value"),
        ))
    return rows


@router.patch(
    "/api/fixed-deposits/{instrument_id}",
    response_model=FixedDepositChangeResponse,
    tags=["portfolio"],
)
def update_fixed_deposit(
    instrument_id: SqliteId, body: FixedDepositTermsRequest, request: Request, conn: DbDep,
) -> FixedDepositChangeResponse:
    require_full_session(request, conn, get_config(request))
    try:
        with write_tx(conn):
            instrument = deposit_for_account(conn, body.account_id, instrument_id)
            previous = deposit_terms(instrument["metadata"])
            if previous.get("tracking") == "summary":
                raise ValueError("Upload a corrected FD snapshot to change a summary fixed deposit.")
            values = {**previous, **body.model_dump(exclude_unset=True)}
            terms = fixed_deposit_terms(
                values.get("reference"), values.get("rate_pct"), values.get("maturity_date")
            )
            validate_maturity_date(
                terms.get("maturity_date"),
                earliest_deposit_date(conn, body.account_id, instrument_id),
            )
            existing = find_deposit(conn, body.account_id, instrument["name"], terms["reference"])
            if existing is not None and int(existing["id"]) != instrument_id:
                raise ValueError(
                    "A deposit with this reference or unnumbered name already exists in this account."
                )
            set_deposit_terms(conn, instrument, terms)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FixedDepositChangeResponse(instrument_id=instrument_id)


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
    staleness = _staleness_limits(conn, cfg)

    def key_check():
        return ("lots", pan, bucket, tuple(sorted(_staleness_limits(conn, cfg).items())))

    key = ("lots", pan, bucket, tuple(sorted(staleness.items())))

    def build() -> list[LotDto]:
        rep = ledger_cache.replay(ledger)
        holdings_map = {
            h.instrument_id: h
            for h in _scope_holdings(ledger_cache, ledger, pan, bucket)
        }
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
                    account_label=format_account_label(acc.institution, acc.external_id, acc.kind),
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

    return ledger_cache.derived(ledger, key, build, key_check=key_check)


def _events_in_scope(ledger: Ledger, pan: str | None, bucket: str) -> list[LedgerEvent]:
    """The rows of the Ledger events list, oldest first."""
    return [
        ev
        for ev in ledger.listed_events
        if (not pan or ledger.accounts[ev.account_id].owner_pan == pan)
        and ledger.instruments[ev.instrument_id].matches_bucket(bucket)
    ]


@router.get("/api/events", response_model=list[RecentEventDto], tags=["portfolio"])
def get_events(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
    limit: int = Query(default=1000, ge=1, le=1_000_000),
) -> list[RecentEventDto]:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    key = ("events", pan, bucket, limit)

    def build() -> list[RecentEventDto]:
        rep = ledger_cache.replay(ledger)
        out: list[RecentEventDto] = []
        for ev in reversed(_events_in_scope(ledger, pan, bucket)):
            ev = ledger.settlement_remainders.get(ev.id, ev)
            out.append(_event_dto(ledger, ev, replay=rep))
            if len(out) >= limit:
                break
        return out

    return ledger_cache.derived(ledger, key, build)


@router.patch("/api/events/{event_id}", response_model=RecentEventDto, tags=["portfolio"])
def patch_event(
    event_id: str,
    body: EventUpdateRequest,
    request: Request,
    conn: DbDep,
) -> RecentEventDto:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        event_id_int = _check_sqlite_id(event_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=f"Active event #{event_id} not found.") from exc
    if event_id_int <= 0:
        raise HTTPException(status_code=404, detail=f"Active event #{event_id} not found.")
    event_id = event_id_int
    try:
        save_key = clean_save_key(body.save_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    empty_edit_fields = {
        name
        for name in (
            "foreign_tax_withheld",
            "dividend_tax_date",
            "dividend_tax_country",
            "vested_shares",
            "withheld_shares",
            "salary_tax_withheld",
            "employer_tax_inr_per_share",
            "rsu_vest_key",
            "linked_vest_key",
            "grant_number",
            "vest_date",
        )
        if getattr(body, name) is None
    }
    save_fp = fingerprint_request_body(body, omit=empty_edit_fields) if save_key else None
    ledger = load_ledger(conn)
    if save_key:
        try:
            prior = find_event_rows(conn, save_key, save_fp or "")
        except SaveKeyConflict as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if prior:
            prior_id = int(prior[0]["id"])
            active = next((ev for ev in ledger.listed_events if ev.id == prior_id), None)
            if active is not None:
                return _event_dto(ledger, active)
            raise HTTPException(
                status_code=409,
                detail="That entry was already changed or deleted; repeating this form won't add it again.",
            )
    shown = next((ev for ev in ledger.listed_events if ev.id == event_id), None)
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
                shown.statement_units, shown_units, shown.raw_amount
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
            voluntary_amount=body.voluntary_amount,
            taxable_corpus=body.taxable_corpus,
            foreign_tax_withheld=body.foreign_tax_withheld,
            dividend_tax_date=body.dividend_tax_date,
            dividend_tax_country=body.dividend_tax_country,
            vested_shares=body.vested_shares,
            withheld_shares=body.withheld_shares,
            salary_tax_withheld=body.salary_tax_withheld,
            employer_tax_inr_per_share=body.employer_tax_inr_per_share,
            rsu_vest_key=body.rsu_vest_key,
            linked_vest_key=body.linked_vest_key,
            grant_number=body.grant_number,
            vest_date=body.vest_date,
            confirm_shortfall=body.confirm_shortfall,
            save_key=save_key,
            save_fingerprint=save_fp,
        )
    except KeyError as exc:
        detail = str(exc.args[0]) if exc.args else str(exc)
        existed = conn.execute(
            "SELECT 1 FROM ledger_events WHERE id = ?", (event_id,)
        ).fetchone()
        if existed is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Entry #{event_id} was changed or deleted in another tab. "
                    "Reload the page and check the entry before editing it again."
                ),
            ) from exc
        raise HTTPException(status_code=404, detail=detail) from exc
    except ShortfallRequiredError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    schedule_price_refresh_if_needed(cfg, conn)
    updated = dict(updated)
    after = load_ledger(conn)
    updated_id = int(updated["id"])
    fresh = next((ev for ev in after.listed_events if ev.id == updated_id), None)
    source_event = after.source_events.get(updated_id)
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
    event_id: str,
    request: Request,
    conn: DbDep,
    confirm_shortfall: bool = Query(default=False),
    body: DeleteEventRequest | None = None,
) -> BulkDeleteEventsResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        event_id_int = _check_sqlite_id(event_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=f"Active event #{event_id} not found.") from exc
    if event_id_int <= 0:
        raise HTTPException(status_code=404, detail=f"Active event #{event_id} not found.")
    event_id = event_id_int
    confirm = bool(
        (body.confirm_shortfall if body is not None else False) or confirm_shortfall
    )
    try:
        from chavanni.core.ledger.mutations import delete_events_detailed

        deleted_records, change_ids = delete_events_detailed(
            conn, [event_id], confirm_shortfall=confirm
        )
    except ShortfallRequiredError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cnt = len(deleted_records)
    if cnt == 0:
        raise HTTPException(status_code=404, detail=f"Active event #{event_id} not found.")
    rsu_expanded = cnt > 1 and any(r.get("rsu_vest_key") for r in deleted_records)
    if change_ids:
        message = f"Deleted the whole NPS scheme change ({cnt} rows)."
    elif rsu_expanded:
        extra = cnt - 1
        message = (
            f"Deleted the RSU vest and {extra} linked cover "
            f"{'sale' if extra == 1 else 'sales'} ({cnt} rows)."
        )
    else:
        message = None
    return BulkDeleteEventsResponse(reversed_events=cnt, message=message)


@router.post("/api/events/bulk-delete", response_model=BulkDeleteEventsResponse, tags=["portfolio"])
def bulk_remove_events(
    body: BulkDeleteEventsRequest,
    request: Request,
    conn: DbDep,
) -> BulkDeleteEventsResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        from chavanni.core.ledger.mutations import delete_events_detailed

        deleted_records, change_ids = delete_events_detailed(
            conn,
            body.event_ids,
            reason=body.reason,
            confirm_shortfall=body.confirm_shortfall,
        )
    except ShortfallRequiredError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cnt = len(deleted_records)
    req_set = {int(i) for i in body.event_ids if int(i) > 0}
    rsu_expanded = any(
        r.get("rsu_vest_key") and int(r["orig_id"]) not in req_set for r in deleted_records
    )
    if change_ids:
        message = f"Deleted the whole NPS scheme change(s) ({cnt} rows)."
    elif rsu_expanded:
        message = f"Deleted the selected RSU vest(s) and their linked cover sales ({cnt} rows)."
    else:
        message = None
    return BulkDeleteEventsResponse(reversed_events=cnt, message=message)



def _keep_unchanged_new_company(conn: sqlite3.Connection, row: sqlite3.Row, payload: dict) -> None:
    """Keep the saved new company when an edit leaves its ISIN as it is.

    Looking the ISIN up again would give the other side of an ISIN link made after the action.
    """
    if row["new_instrument_id"] is None or payload.get("new_instrument_id") is not None:
        return
    target = conn.execute(
        "SELECT isin FROM instruments WHERE id = ?", (row["new_instrument_id"],)
    ).fetchone()
    requested = clean_isin(payload.get("new_isin"))
    if target is not None and requested and requested == clean_isin(target["isin"]):
        payload["new_instrument_id"] = row["new_instrument_id"]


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
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RemoveInstrumentResponse(**res)


@actions_router.post("/api/manual-events", tags=["portfolio"])
def add_manual_event(body: ManualEventRequest, request: Request, conn: DbDep) -> dict:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        save_key = clean_save_key(body.save_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # A legacy retry without the newer fields keeps its original request fingerprint.
    empty_new_fields = {
        name
        for name in (
            "fd_reference",
            "fd_rate_pct",
            "fd_maturity_date",
            "fd_instrument_id",
            "more_dates",
            "existing_instrument_id",
            "confirm_different_instrument",
            "indian_listed",
            "foreign_tax_withheld",
            "dividend_tax_date",
            "dividend_tax_country",
            "rsu_vest_key",
            "linked_vest_key",
            "vested_shares",
            "withheld_shares",
            "salary_tax_withheld",
            "employer_tax_inr_per_share",
            "grant_number",
            "vest_date",
            "cover_sale_date",
            "cover_sale_shares",
            "cover_sale_price",
            "cover_sale_amount",
            "cover_sale_fees",
        )
        if not getattr(body, name) and getattr(body, name) is not False
    }
    if body.confirm_different_instrument is False:
        empty_new_fields.add("confirm_different_instrument")
    if body.indian_listed is None:
        empty_new_fields.add("indian_listed")
    from chavanni.core.ingest.pipeline.common import check_or_release_isin_currency_conflict
    from chavanni.core.ledger.models import (
        normalize_currency,
        validate_instrument_currency_rules,
    )

    if normalize_currency(body.currency) == "INR":
        empty_new_fields.add("currency")
    if body.event_type.strip().upper() == "RSU_VEST" and "quantity" not in body.model_fields_set:
        empty_new_fields.add("quantity")
    save_fp = fingerprint_request_body(body, omit=empty_new_fields) if save_key else None
    now = datetime.now(UTC).isoformat()
    pan = body.pan.strip().upper()
    if not _PAN_RE.match(pan):
        raise HTTPException(status_code=400, detail="PAN must match format ABCDE1234F.")
    kind = body.kind.strip().lower()
    if kind not in _ALLOWED_MANUAL_KINDS:
        raise HTTPException(status_code=400, detail=f"Unsupported instrument kind '{body.kind}'.")
    kind = kind_for_isin(kind, clean_isin(body.isin) if body.isin else None)
    ev_type = body.event_type.strip().upper()
    if ev_type not in _ALLOWED_MANUAL_EVENTS:
        raise HTTPException(status_code=400, detail=f"Unsupported event_type '{body.event_type}'.")
    if ev_type == "VALUATION" and kind not in ("custom", "epf", "ppf"):
        raise HTTPException(
            status_code=400,
            detail="A valuation is only for EPF, PPF and custom assets.",
        )
    raw_name = str(body.name or "").strip()
    raw_isin = clean_isin(body.isin) if body.isin else None
    raw_ticker = str(body.ticker or "").strip().upper() or None
    try:
        clean_currency = validate_instrument_currency_rules(
            currency=body.currency,
            kind=kind,
            isin=raw_isin,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if clean_currency != "INR" and body.indian_listed is True:
        raise HTTPException(
            status_code=400,
            detail="A share in a foreign currency cannot be marked as listed in India.",
        )
    if kind != FIXED_DEPOSIT_KIND and (
        body.fd_reference or body.fd_rate_pct or body.fd_maturity_date or body.fd_instrument_id
    ):
        raise HTTPException(status_code=400, detail="FD details apply only to fixed deposits.")
    if kind == FIXED_DEPOSIT_KIND and (raw_isin or raw_ticker):
        raise HTTPException(
            status_code=400, detail="Use a name for the fixed deposit and leave ISIN and ticker blank."
        )
    existing_inst_id: int | None = None
    existing_inst_row = None
    try:
        if kind not in ("nps", FIXED_DEPOSIT_KIND):
            if body.existing_instrument_id is not None:
                existing_inst_row = conn.execute(
                    "SELECT * FROM instruments WHERE id = ?",
                    (int(body.existing_instrument_id),),
                ).fetchone()
                if existing_inst_row is None:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Instrument {body.existing_instrument_id} not found.",
                    )
                ex_kind = str(existing_inst_row["kind"] or "")
                eff_ex_kind = _effective_kind_for_row(existing_inst_row)
                kind_compatible = (
                    ex_kind != "benchmark"
                    and (
                        ex_kind == kind
                        or eff_ex_kind == kind
                        or (ex_kind in ("equity", "etf") and kind in ("equity", "etf"))
                    )
                )
                if not kind_compatible:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Instrument #{body.existing_instrument_id} does not match kind '{kind}'.",
                    )
                ex_isin = str(existing_inst_row["isin"] or "").strip().upper()
                ex_ticker = str(existing_inst_row["ticker"] or "").strip().upper()
                if raw_isin and ex_isin and ex_isin != raw_isin:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Instrument #{body.existing_instrument_id} has a different ISIN.",
                    )
                if raw_ticker and ex_ticker and ex_ticker != raw_ticker and (not raw_isin or ex_isin != raw_isin):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Instrument #{body.existing_instrument_id} has a different ticker.",
                    )
                ex_ccy = normalize_currency(existing_inst_row["currency"])
                if ex_ccy != clean_currency:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"Instrument #{body.existing_instrument_id} is in {ex_ccy}, "
                            f"which does not match currency {clean_currency}."
                        ),
                    )
            if existing_inst_row is None and raw_isin:
                cand_isin_row = resolve_isin_row(conn, raw_isin)
                if cand_isin_row is not None:
                    if normalize_currency(cand_isin_row["currency"]) == clean_currency:
                        existing_inst_row = cand_isin_row
                    else:
                        check_or_release_isin_currency_conflict(
                            conn, raw_isin, clean_currency, release=False
                        )
            if existing_inst_row is None and raw_ticker and not raw_isin:
                if kind in ("equity", "etf"):
                    from chavanni.core.ledger.listing import indian_ticker_matches
                    from chavanni.core.tax.fund_class import indian_listed_answer

                    # Only reuse an existing ISIN-less instrument with the same ticker and currency;
                    # never silently attach an ISIN-less entry to an Indian-ISIN catalogue row (#327).
                    existing_unlisted = conn.execute(
                        """
                        SELECT * FROM instruments
                        WHERE upper(trim(coalesce(ticker, ''))) = ?
                          AND kind = ?
                          AND coalesce(trim(isin), '') = ''
                          AND upper(trim(coalesce(currency, 'INR'))) = ?
                        ORDER BY id LIMIT 1
                        """,
                        (raw_ticker, kind, clean_currency),
                    ).fetchone()
                    if clean_currency == "INR":
                        already_marked_not_indian = False
                        if existing_unlisted is not None:
                            try:
                                ex_meta = json.loads(existing_unlisted["metadata"] or "{}")
                            except (TypeError, ValueError):
                                ex_meta = {}
                            already_marked_not_indian = (
                                indian_listed_answer(ex_meta if isinstance(ex_meta, dict) else {})
                                is False
                            )
                        nse_matches = indian_ticker_matches(conn, raw_ticker, kind=kind)
                        if (
                            nse_matches
                            and not body.confirm_different_instrument
                            and not already_marked_not_indian
                        ):
                            first = nse_matches[0]
                            raise HTTPException(
                                status_code=409,
                                detail={
                                    "code": "ticker_matches_indian_share",
                                    "message": (
                                        f"Ticker {raw_ticker} matches {first['name']} ({first['isin']}) "
                                        f"on {first['exchange']}. Choose that share or confirm this is "
                                        "a different share."
                                    ),
                                    "matches": nse_matches,
                                },
                            )
                    existing_inst_row = existing_unlisted
                else:
                    existing_inst_row = _find_instrument_by_ticker(
                        conn, raw_ticker, kind, currency=clean_currency
                    )
            if existing_inst_row is None and not raw_isin and not raw_ticker and raw_name:
                existing_inst_row = conn.execute(
                    "SELECT * FROM instruments WHERE kind = ? AND lower(name) = lower(?) "
                    "AND isin IS NULL AND ticker IS NULL "
                    "AND upper(trim(coalesce(currency, 'INR'))) = ? ORDER BY id LIMIT 1",
                    (kind, raw_name, clean_currency),
                ).fetchone()
                if existing_inst_row is None:
                    candidates = conn.execute(
                        "SELECT * FROM instruments WHERE kind != 'benchmark' "
                        "AND lower(name) = lower(?) AND isin IS NULL AND ticker IS NULL "
                        "AND upper(trim(coalesce(currency, 'INR'))) = ? ORDER BY id",
                        (raw_name, clean_currency),
                    ).fetchall()
                    existing_inst_row = next(
                        (row for row in candidates if _effective_kind_for_row(row) == kind),
                        None,
                    )
            if existing_inst_row is not None:
                existing_inst_id = int(existing_inst_row["id"])
        if existing_inst_id is not None:
            # Adding to an existing imported holding keeps its stored name/ISIN/ticker; validation
            # rules for a new holding do not refuse an old imported name or ISIN.
            inst_name = raw_name or str(existing_inst_row["name"] or "")
            isin_value = raw_isin or clean_isin(existing_inst_row["isin"])
            ticker_value = raw_ticker or (
                str(existing_inst_row["ticker"]).upper() if existing_inst_row["ticker"] else None
            )
        else:
            inst_name = normalize_account_name(raw_name, field="Holding name")
            isin_value = raw_isin
            ticker_value = (
                normalize_account_name(raw_ticker, field="Ticker").upper() if raw_ticker else None
            )
    except IngestionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not inst_name and kind != "nps":
        raise HTTPException(status_code=400, detail="Instrument name is required.")
    try:
        trade_d = parse_event_date(body.trade_date)
        trade_dates = [trade_d, *(parse_event_date(day) for day in body.more_dates)]
        if len(trade_dates) > 1:
            if kind not in ("epf", "ppf", FIXED_DEPOSIT_KIND) or ev_type not in (
                "CONTRIBUTION", "INTEREST"
            ):
                raise ValueError(
                    "Only a contribution to, or interest on, an EPF, a PPF or a fixed deposit can "
                    "be added on several dates at once."
                )
            if len(set(trade_dates)) != len(trade_dates):
                raise ValueError("Each date can be in the list only once.")
        if kind == "nps" and ev_type in ("DIVIDEND", "DIVIDEND_REINVEST", "INTEREST"):
            raise ValueError(
                f"{ev_type} is not supported for NPS; NPS tax isn't supported yet."
            )
        if kind == "nps" and ev_type in ("TRANSFER_IN", "TRANSFER_OUT"):
            raise ValueError(
                "NPS TRANSFER_IN/TRANSFER_OUT is a scheme change with two legs. "
                "Enter it as a scheme change in Holdings -> NPS (or POST /api/nps/scheme-changes)."
            )
        if kind in ("epf", "ppf") and ev_type in ("TRANSFER_IN", "TRANSFER_OUT"):
            raise ValueError(
                "EPF and PPF accounts don't support transfers. Enter a WITHDRAWAL or an "
                "OPENING_LOT balance instead."
            )
        if kind in ("epf", "ppf") and ev_type in ("DIVIDEND", "DIVIDEND_REINVEST"):
            raise ValueError(
                "EPF and PPF accounts don't support dividends. Enter INTEREST or a "
                "CONTRIBUTION instead."
            )
        if kind == "custom" and ev_type in ("CONTRIBUTION", "WITHDRAWAL"):
            validate_custom_event(
                event_type=ev_type, instrument_kind=kind, quantity=ZERO, amount=ZERO
            )
        if (
            kind == "custom"
            and (ev_type in QUANTITY_REQUIRED_EVENT_TYPES or ev_type == "VALUATION")
            and (
                "quantity" not in body.model_fields_set
                or not str(body.quantity or "").strip()
            )
        ):
            if ev_type == "VALUATION":
                raise ValueError(
                    "Enter the number of units this stated value is for. A custom asset is counted "
                    "in units; for a one-off asset such as a plot, enter 1."
                )
            raise ValueError(
                "Enter the number of units for this custom asset. For a one-off asset such as a "
                "plot, enter 1."
            )
        from chavanni.core.rsu import (
            RSU_ALL_DETAIL_KEYS,
            RSU_GRANT_NUMBER_KEY,
            RSU_LINKED_VEST_KEY,
            RSU_VEST_DATE_KEY,
            RSU_VEST_KEY,
            RSU_WITHHELD_SHARES_KEY,
            active_linked_cover_sales,
            active_vests_for_key,
            new_manual_rsu_vest_key,
            validate_rsu_detail,
        )

        has_cover_sale = any(
            str(getattr(body, k) or "").strip()
            for k in (
                "cover_sale_date",
                "cover_sale_shares",
                "cover_sale_price",
                "cover_sale_amount",
                "cover_sale_fees",
            )
        )
        if has_cover_sale and ev_type != "RSU_VEST":
            raise ValueError("Cover sale fields are only supported when adding an RSU_VEST.")
        if ev_type == "RSU_VEST" and kind != "equity":
            raise ValueError("RSU vests are only supported for equity instruments.")

        raw_vested_text = str(body.vested_shares or "").strip()
        raw_withheld_text = str(body.withheld_shares or "").strip()
        vested_in = parse_event_decimal("vested_shares", raw_vested_text) if raw_vested_text else None
        withheld_in = (
            parse_event_decimal("withheld_shares", raw_withheld_text) if raw_withheld_text else None
        )
        if has_cover_sale and withheld_in is not None and withheld_in > ZERO:
            raise ValueError(
                "Choose either shares withheld for tax or shares sold to cover tax, not both."
            )
        if (
            ev_type == "RSU_VEST"
            and vested_in is not None
            and withheld_in is not None
            and "quantity" not in body.model_fields_set
        ):
            qty_d = vested_in - withheld_in
        elif (
            ev_type == "RSU_VEST"
            and vested_in is not None
            and withheld_in is None
            and "quantity" not in body.model_fields_set
        ):
            qty_d = vested_in
        else:
            qty_d = parse_event_decimal("quantity", body.quantity)
        if has_cover_sale and vested_in is not None and abs(qty_d - vested_in) > Decimal("0.000001"):
            raise ValueError(
                "With a cover sale, shares received on the vest must equal vested_shares "
                "(gross shares), without also withholding shares."
            )
        costly_acq = ev_type in {
            "OPENING_LOT",
            "SWITCH_IN",
            "SWITCH_IN_MERGER",
            "DIVIDEND_REINVEST",
            "SGB_ISSUE",
            "RSU_VEST",
            "SEGREGATION",
        }
        raw_amount_text = (body.amount or "").strip()
        if kind == "custom":
            validate_custom_amount_present(
                event_type=ev_type, instrument_kind=kind, amount_text=body.amount
            )
        if (costly_acq and not raw_amount_text) or (
            kind == "custom"
            and ev_type in ("TRANSFER_IN", "TRANSFER_OUT")
            and not raw_amount_text
        ):
            amt_d = ZERO
        else:
            amt_d = parse_event_decimal("amount", body.amount)
        amount_missing_or_zero = amt_d == ZERO
        if kind == "custom":
            validate_custom_event(
                event_type=ev_type, instrument_kind=kind, quantity=qty_d, amount=amt_d
            )
        if kind == "nps" and ev_type == "BUY":
            from chavanni.core.nps import parse_nps_nav

            px_d = parse_nps_nav(body.price)
        elif costly_acq and amount_missing_or_zero and (
            not body.price.strip() or "price" not in body.model_fields_set
        ):
            # A zero or missing amount means cost unknown; an omitted/blank price is not a
            # positive price to refuse against it (#165).
            px_d = ZERO
        elif kind == "custom" and ev_type == "VALUATION":
            px_d = custom_valuation_price(amt_d, qty_d)
        else:
            px_d = parse_event_decimal("price", body.price)
        # When an RSU vest sends shares and per-share FMV without an explicit amount string,
        # derive the exact Decimal amount on the server so JS float drift never enters the ledger.
        if (
            ev_type == "RSU_VEST"
            and body.amount is None
            and qty_d > ZERO
            and px_d > ZERO
        ):
            amt_d = (qty_d * px_d).quantize(Decimal("0.01"))
        fees_d = parse_event_decimal("fees", body.fees.strip() or "0")
        if kind == FIXED_DEPOSIT_KIND:
            validate_fixed_deposit_event(
                ev_type, amount=amt_d, fees=fees_d, quantity=qty_d, price=px_d
            )
        validate_event_values(ev_type, qty_d, px_d, amt_d)
        if ev_type == "RSU_VEST" and (vested_in is not None or withheld_in is not None) and px_d > ZERO and amt_d > ZERO:
            # Structured RSU vest with gross/withheld fields must match net_shares * FMV tightly.
            expected_net_amt = qty_d * px_d
            if abs(expected_net_amt - amt_d) > Decimal("0.05") + qty_d * Decimal("0.0005"):
                raise ValueError(
                    "RSU vest amount must match shares received × market value per share."
                )

        cover_sale_spec: dict[str, object] | None = None
        if has_cover_sale:
            if not str(body.cover_sale_date or "").strip():
                raise ValueError("Enter the cover sale date.")
            cover_d = parse_event_date(str(body.cover_sale_date).strip())
            if cover_d > today_ist():
                raise ValueError("Cover sale date cannot be in the future.")
            if cover_d < trade_d:
                raise ValueError(
                    f"Cover sale date ({cover_d.isoformat()}) cannot be before the vest date "
                    f"({trade_d.isoformat()})."
                )
            if not str(body.cover_sale_shares or "").strip():
                raise ValueError("Enter the number of shares sold to cover tax.")
            cover_qty = parse_event_decimal("cover_sale_shares", str(body.cover_sale_shares))
            if cover_qty <= ZERO:
                raise ValueError("cover_sale_shares must be greater than zero.")
            raw_cpx = str(body.cover_sale_price or "").strip()
            raw_camt = str(body.cover_sale_amount or "").strip()
            if not raw_cpx and not raw_camt:
                raise ValueError("Enter the cover sale price per share or total proceeds.")
            if raw_cpx and raw_camt:
                cover_px = parse_event_decimal("cover_sale_price", raw_cpx)
                cover_amt = parse_event_decimal("cover_sale_amount", raw_camt)
            elif raw_cpx:
                cover_px = parse_event_decimal("cover_sale_price", raw_cpx)
                cover_amt = (cover_qty * cover_px).quantize(Decimal("0.01"))
            else:
                cover_amt = parse_event_decimal("cover_sale_amount", raw_camt)
                cover_px = (cover_amt / cover_qty).quantize(Decimal("0.00000001"))
            if cover_px <= ZERO or cover_amt <= ZERO:
                raise ValueError(
                    "Cover sale price and proceeds must be greater than zero."
                )
            cover_fees = parse_event_decimal(
                "cover_sale_fees", str(body.cover_sale_fees or "0").strip() or "0"
            )
            if cover_fees < ZERO:
                raise ValueError("cover_sale_fees cannot be negative.")
            validate_event_values("SELL", cover_qty, cover_px, cover_amt)
            cover_sale_spec = {
                "trade_date": cover_d,
                "quantity": cover_qty,
                "price": cover_px,
                "amount": cover_amt,
                "fees": cover_fees,
            }
        if kind == "nps":
            from chavanni.core.nps import (
                normalize_scheme_name,
                parse_nps_metadata,
                validate_nps_contribution_amounts,
            )

            normalize_scheme_name(inst_name)
            nps_meta = parse_nps_metadata(
                scheme_code=body.scheme_code or body.ticker or "",
                pension_fund_manager=body.pension_fund_manager or "",
                asset_class=body.asset_class,
                tier=body.nps_tier or "",
            )
            detail = validate_nps_contribution_amounts(
                event_type=ev_type,
                total=amt_d,
                employee_amount=body.employee_amount,
                employer_amount=body.employer_amount,
                voluntary_amount=body.voluntary_amount,
            )
            if ev_type == "BUY":
                detail["nps_contribution"] = True
            if body.cost_known is not None:
                detail["cost_known"] = bool(body.cost_known)
            epf_detail = detail
        else:
            nps_meta = None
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
            if body.cost_known is not None:
                epf_detail["cost_known"] = bool(body.cost_known)
            if (
                kind == "custom"
                and amt_d == ZERO
                and ev_type
                in (
                    "BUY",
                    "OPENING_LOT",
                    "SWITCH_IN",
                    "DIVIDEND_REINVEST",
                    "SGB_ISSUE",
                    "RSU_VEST",
                    "SEGREGATION",
                )
                and "cost_known" not in epf_detail
            ):
                # Entering 0 in the amount field says nothing was paid: a known zero cost.
                epf_detail["cost_known"] = True
        from chavanni.core.ledger.mutations import validate_foreign_dividend_fields

        epf_detail.update(
            validate_foreign_dividend_fields(
                event_type=ev_type,
                gross_amount=amt_d,
                foreign_tax_withheld=body.foreign_tax_withheld,
                dividend_tax_date=body.dividend_tax_date,
                dividend_tax_country=body.dividend_tax_country,
            )
        )
        rsu_payload = {
            k: getattr(body, k)
            for k in RSU_ALL_DETAIL_KEYS
            if hasattr(body, k) and getattr(body, k) not in (None, "")
        }
        if ev_type == "RSU_VEST":
            # Give every manual RSU vest a stable source key so a later cover sale can link to it.
            rsu_payload.setdefault(RSU_VEST_KEY, new_manual_rsu_vest_key())
        if rsu_payload:
            epf_detail.update(
                validate_rsu_detail(
                    event_type=ev_type,
                    quantity=qty_d,
                    detail=rsu_payload,
                    price=px_d,
                    amount=amt_d,
                    currency=clean_currency,
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        with write_tx(conn):
            existing = find_event_rows(conn, save_key, save_fp or "")
            if existing:
                require_event_rows_active(conn, existing)
                first = existing[0]
                detail_obj = json.loads(first["detail"] or "{}")
                reply = dict(detail_obj.get("save_reply") or {})
                reply["event_id"] = int(first["id"])
                reply["event_ids"] = [int(row["id"]) for row in existing]
                return reply
            if conn.execute("SELECT 1 FROM pans WHERE pan = ?", (pan,)).fetchone() is None:
                is_first = conn.execute("SELECT count(*) FROM pans").fetchone()[0] == 0
                conn.execute(
                    "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
                    (pan, f"Member {pan[-4:]}", 1 if is_first else 0, now),
                )
            if kind == "nps":
                from chavanni.core.nps import (
                    find_or_create_nps_account,
                    find_or_create_nps_instrument,
                )

                if not body.pran:
                    raise ValueError("PRAN is required for an NPS entry.")
                acc_id = find_or_create_nps_account(
                    conn, pan=pan, pran=body.pran, tier=nps_meta.tier, now=now
                )
                inst_id = find_or_create_nps_instrument(
                    conn, nps_meta, name=inst_name or None
                )
            else:
                from chavanni.core.ingest.accounts import resolve_manual_account

                account_isins: tuple[str, ...] | None = None
                if existing_inst_id is not None and existing_inst_row is not None:
                    stored_isin = clean_isin(existing_inst_row["isin"])
                    if stored_isin:
                        account_isins = (stored_isin,)
                elif isin_value and valid_isin_format(isin_value):
                    account_isins = (isin_value,)
                _resolved, acc_row = resolve_manual_account(
                    conn,
                    pan=pan,
                    inst_kind=kind,
                    institution=body.account_institution,
                    external_id=body.account_external_id,
                    account_id=body.account_id,
                    file_isins=account_isins,
                    inst_isin=account_isins[0] if account_isins else None,
                    now=now,
                    confirm_shared_folio=body.confirm_shared_folio,
                )
                assert acc_row is not None
                acc_id = int(acc_row["id"])

                if kind == FIXED_DEPOSIT_KIND:
                    terms = fixed_deposit_terms(
                        body.fd_reference, body.fd_rate_pct, body.fd_maturity_date
                    )
                    if body.fd_instrument_id is not None:
                        inst = deposit_for_account(conn, acc_id, body.fd_instrument_id)
                        ensure_deposit_tracking(inst, summary=False)
                        if terms["reference"] and terms["reference"] != deposit_terms(inst["metadata"]).get("reference"):
                            raise ValueError("The FD reference does not match the selected deposit.")
                    else:
                        inst = find_deposit(conn, acc_id, inst_name, terms["reference"], summary=False)
                    if inst is not None:
                        inst_id = int(inst["id"])
                        earliest = earliest_deposit_date(conn, acc_id, inst_id)
                        first_day = min([*trade_dates, *([earliest] if earliest else [])])
                        if body.fd_rate_pct or body.fd_maturity_date:
                            previous = deposit_terms(inst["metadata"])
                            merged = fixed_deposit_terms(
                                previous.get("reference"),
                                body.fd_rate_pct if body.fd_rate_pct else previous.get("rate_pct"),
                                body.fd_maturity_date if body.fd_maturity_date else previous.get("maturity_date"),
                            )
                            validate_maturity_date(merged.get("maturity_date"), first_day)
                            set_deposit_terms(conn, inst, merged)
                    else:
                        validate_maturity_date(terms.get("maturity_date"), min(trade_dates))
                        inst_id = create_deposit(conn, inst_name, terms)
                else:
                    inst = None
                    if existing_inst_id is not None:
                        inst = conn.execute(
                            "SELECT id FROM instruments WHERE id = ?", (existing_inst_id,)
                        ).fetchone()
                    if inst is None and isin_value:
                        cand_isin = resolve_isin_row(conn, isin_value)
                        if cand_isin is not None:
                            if normalize_currency(cand_isin["currency"]) == clean_currency:
                                inst = cand_isin
                            else:
                                check_or_release_isin_currency_conflict(
                                    conn, isin_value, clean_currency, release=True
                                )
                    if inst is None and ticker_value and not isin_value:
                        if kind in ("equity", "etf"):
                            inst = conn.execute(
                                """
                                SELECT id FROM instruments
                                WHERE upper(trim(coalesce(ticker, ''))) = ?
                                  AND kind = ?
                                  AND coalesce(trim(isin), '') = ''
                                  AND upper(trim(coalesce(currency, 'INR'))) = ?
                                ORDER BY id LIMIT 1
                                """,
                                (ticker_value, kind, clean_currency),
                            ).fetchone()
                        else:
                            inst = _find_instrument_by_ticker(
                                conn, ticker_value, kind, currency=clean_currency
                            )
                    if inst is None and not isin_value and not ticker_value:
                        # For manual entries without an ISIN or ticker, reuse the same
                        # unnamed-identifier instrument by kind, name and currency.
                        inst = conn.execute(
                            "SELECT id FROM instruments WHERE kind = ? AND lower(name) = lower(?) "
                            "AND isin IS NULL AND ticker IS NULL "
                            "AND upper(trim(coalesce(currency, 'INR'))) = ?",
                            (kind, inst_name, clean_currency),
                        ).fetchone()
                    if inst is None:
                        if isin_value:
                            if not valid_isin_format(isin_value):
                                raise ValueError(
                                    "ISIN must be 12 letters or digits (for example INE040A01034)."
                                )
                            if not valid_isin_check_digit(isin_value):
                                raise ValueError(
                                    "ISIN has a wrong check digit. Check the ISIN and try again."
                                )
                            check_or_release_isin_currency_conflict(
                                conn, isin_value, clean_currency, release=True
                            )
                        from chavanni.core.tax.fund_class import (
                            INDIAN_LISTED_METADATA_KEY,
                            is_indian_isin,
                        )

                        new_meta: dict[str, object] = {}
                        if (
                            clean_currency == "INR"
                            and kind in ("equity", "etf")
                            and body.indian_listed is not None
                        ):
                            new_meta[INDIAN_LISTED_METADATA_KEY] = bool(body.indian_listed)
                        new_exchange = (
                            "NSE"
                            if (
                                clean_currency == "INR"
                                and (
                                    kind == "sgb"
                                    or (
                                        kind in ("equity", "etf")
                                        and (
                                            is_indian_isin(isin_value)
                                            or body.indian_listed is True
                                        )
                                    )
                                )
                            )
                            else None
                        )
                        inst_id = int(
                            conn.execute(
                                """
                                INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata)
                                VALUES (?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    kind,
                                    isin_value,
                                    ticker_value,
                                    new_exchange,
                                    inst_name,
                                    clean_currency,
                                    json.dumps(new_meta, sort_keys=True),
                                ),
                            ).lastrowid
                        )
                    else:
                        inst_id = int(inst["id"])

            acc_row = conn.execute(
                "SELECT kind, institution, external_id FROM accounts WHERE id = ?",
                (acc_id,),
            ).fetchone()
            assert acc_row is not None
            account_label_out = format_account_label(
                acc_row["institution"], acc_row["external_id"], acc_row["kind"]
            )
            account_external_out = (
                mask_pran(str(acc_row["external_id"]))
                if acc_row["kind"] == "nps"
                else str(acc_row["external_id"])
            )
            account_institution_out = str(acc_row["institution"])
            account_kind_out = str(acc_row["kind"])
            save_reply = {
                "instrument_id": inst_id,
                "account_id": acc_id,
                "account_label": account_label_out,
                "account_external_id": account_external_out,
                "account_institution": account_institution_out,
                "account_kind": account_kind_out,
            }
            if save_key:
                epf_detail = with_save_meta(epf_detail, save_key, save_fp)
                epf_detail["save_reply"] = save_reply
            if ev_type == "SELL" and epf_detail.get(RSU_LINKED_VEST_KEY):
                target_vests = active_vests_for_key(
                    conn,
                    instrument_id=inst_id,
                    vest_key=str(epf_detail[RSU_LINKED_VEST_KEY]),
                    owner_pan=pan,
                )
                for tv in target_vests:
                    vest_d = date.fromisoformat(str(tv["trade_date"])[:10])
                    if trade_d < vest_d:
                        raise ValueError(
                            f"Cover sale date ({trade_d.isoformat()}) cannot be before its "
                            f"linked RSU vest on {vest_d.isoformat()}."
                        )
                    tv_det = json.loads(tv["detail"] or "{}") if tv["detail"] else {}
                    if (
                        isinstance(tv_det, dict)
                        and tv_det.get(RSU_WITHHELD_SHARES_KEY) not in (None, "")
                        and Decimal(str(tv_det[RSU_WITHHELD_SHARES_KEY])) > ZERO
                    ):
                        raise ValueError(
                            "That RSU vest already uses shares withheld for tax and cannot also "
                            "link a cover sale."
                        )
            if ev_type == "RSU_VEST" and epf_detail.get(RSU_VEST_KEY):
                vkey_str = str(epf_detail[RSU_VEST_KEY])
                existing_covers = active_linked_cover_sales(
                    conn,
                    instrument_id=inst_id,
                    vest_key=vkey_str,
                    owner_pan=pan,
                )
                if existing_covers:
                    if (
                        epf_detail.get(RSU_WITHHELD_SHARES_KEY) not in (None, "")
                        and Decimal(str(epf_detail[RSU_WITHHELD_SHARES_KEY])) > ZERO
                    ):
                        raise ValueError(
                            "Cannot combine withheld shares with linked cover sales on the same vest."
                        )
                    earliest_cover = min(
                        date.fromisoformat(str(c["trade_date"])[:10]) for c in existing_covers
                    )
                    if trade_d > earliest_cover:
                        raise ValueError(
                            f"RSU vest date ({trade_d.isoformat()}) cannot be after its linked "
                            f"cover sale on {earliest_cover.isoformat()}."
                        )
                existing_vests = active_vests_for_key(
                    conn,
                    instrument_id=inst_id,
                    vest_key=vkey_str,
                    owner_pan=pan,
                )
                for ev_row in existing_vests:
                    if str(ev_row["trade_date"])[:10] != trade_d.isoformat():
                        raise ValueError(
                            f"Another RSU vest on {str(ev_row['trade_date'])[:10]} already uses "
                            "this vest key. Give each vest date its own key."
                        )
            before_unmatched: dict[tuple[int, int, date], Decimal] | None = (
                None
                if body.confirm_shortfall and kind != "nps"
                else unmatched_units_by_key(conn, [inst_id])
            )
            event_ids = [
                insert_manual_event(
                    conn,
                    account_id=acc_id,
                    instrument_id=inst_id,
                    event_type=ev_type,
                    trade_date=day,
                    quantity=qty_d,
                    price=px_d,
                    amount=amt_d,
                    fees=fees_d,
                    currency=clean_currency,
                    now=now,
                    detail=epf_detail,
                )
                for day in trade_dates
            ]
            if cover_sale_spec is not None:
                cover_detail: dict[str, object] = {
                    RSU_LINKED_VEST_KEY: str(epf_detail[RSU_VEST_KEY]),
                    RSU_VEST_DATE_KEY: trade_d.isoformat(),
                }
                if epf_detail.get(RSU_GRANT_NUMBER_KEY):
                    cover_detail[RSU_GRANT_NUMBER_KEY] = str(epf_detail[RSU_GRANT_NUMBER_KEY])
                if save_key:
                    cover_detail = with_save_meta(cover_detail, save_key, save_fp)
                    cover_detail["save_reply"] = save_reply
                cover_id = insert_manual_event(
                    conn,
                    account_id=acc_id,
                    instrument_id=inst_id,
                    event_type="SELL",
                    trade_date=cover_sale_spec["trade_date"],
                    quantity=cover_sale_spec["quantity"],
                    price=cover_sale_spec["price"],
                    amount=cover_sale_spec["amount"],
                    fees=cover_sale_spec["fees"],
                    currency=clean_currency,
                    now=now,
                    detail=cover_detail,
                )
                event_ids.append(cover_id)
            if before_unmatched is not None:
                check_new_shortfalls(conn, [inst_id], before_unmatched)
    except ShortfallRequiredError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    except SaveKeyGone as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        from chavanni.core.ingest.models import SharedFolioConfirmationRequired

        if isinstance(exc, SharedFolioConfirmationRequired):
            raise HTTPException(
                status_code=409,
                detail={"code": "shared_folio", "message": str(exc)},
            ) from exc
        if isinstance(exc, LookupError):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if isinstance(exc, (ValueError, IngestionError)):
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        raise
    schedule_price_refresh_if_needed(cfg, conn)
    return {"event_id": event_ids[0], "event_ids": event_ids, **save_reply}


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


@contextlib.contextmanager
def _corporate_action_errors():
    try:
        yield
    except SaveKeyConflict as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except corp_actions.CorporateActionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except corp_actions.CorporateActionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except corp_actions.CorporateActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _require_new_company_isin(row: sqlite3.Row, payload: dict) -> None:
    if (
        row["action_kind"] in ("MERGER", "DEMERGER")
        and row["new_instrument_id"] is not None
        and payload.get("new_instrument_id") is None
        and not str(payload.get("new_isin") or "").strip()
    ):
        raise HTTPException(
            status_code=400,
            detail="The new company needs an ISIN. An edit can't clear it; delete this action "
            "and add it again.",
        )
    if (
        row["action_kind"] == "ISIN_CHANGE"
        and not str(payload.get("new_isin") or "").strip()
        and payload.get("new_instrument_id") is None
    ):
        raise HTTPException(
            status_code=400,
            detail="An ISIN change needs the new ISIN. An edit can't clear it; delete this "
            "action and add it again.",
        )


@actions_router.post("/api/corporate-actions", response_model=CorporateActionSavedResponse, tags=["portfolio"])
def add_corporate_action(
    body: CorporateActionRequest, request: Request, conn: DbDep
) -> CorporateActionSavedResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        save_key = clean_save_key(body.save_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_fp = fingerprint_request_body(body) if save_key else None
    draft = dataclasses.replace(
        _draft_from(body), save_key=save_key, save_fingerprint=save_fp
    )
    with _corporate_action_errors():
        with write_tx(conn):
            existing = find_action_row(conn, save_key, save_fp or "")
            if existing is not None:
                if existing["retired_at"] is not None:
                    raise HTTPException(status_code=409, detail=SAVE_GONE_MESSAGE)
                return CorporateActionSavedResponse(id=int(existing["id"]), status="saved")
            new_id = corp_actions.create_action(conn, draft)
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
    try:
        save_key = clean_save_key(body.save_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_fp = fingerprint_request_body(body) if save_key else None
    if save_key:
        try:
            existing = find_action_row(conn, save_key, save_fp or "")
        except SaveKeyConflict as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if existing is not None:
            if existing["retired_at"] is not None:
                raise HTTPException(status_code=409, detail=SAVE_GONE_MESSAGE)
            return CorporateActionSavedResponse(id=int(existing["id"]), status="saved")
    row = conn.execute("SELECT * FROM corporate_actions WHERE id = ?", (action_id,)).fetchone()
    if row is None or row["retired_at"] is not None:
        raise HTTPException(status_code=404, detail=f"Corporate action #{action_id} not found.")
    merged_body = body.model_dump()
    _require_new_company_isin(row, merged_body)
    _keep_unchanged_new_company(conn, row, merged_body)
    merged_body.pop("save_key", None)
    draft = dataclasses.replace(
        _draft_from(
            CorporateActionRequest(
                instrument_id=row["instrument_id"],
                action_kind=row["action_kind"],
                **merged_body,
            )
        ),
        save_key=save_key,
        save_fingerprint=save_fp,
    )
    with _corporate_action_errors():
        with write_tx(conn):
            new_id = corp_actions.edit_action(conn, action_id, draft)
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
    with _corporate_action_errors():
        corp_actions.delete_action(conn, action_id)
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
    """Units and average cost before and after, by the same replay that saving uses.

    The save runs inside a transaction that is always rolled back, so every refusal and every
    figure come from the real save/replay path (issue #26, B4).
    """
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    replacing_id = body.replaces_id
    if replacing_id is not None:
        old = conn.execute(
            "SELECT * FROM corporate_actions WHERE id = ? AND retired_at IS NULL",
            (replacing_id,),
        ).fetchone()
        if old is None:
            raise HTTPException(
                status_code=404, detail=f"Corporate action #{replacing_id} not found."
            )
        old_source = int(old["instrument_id"])
        source_group = set(instrument_group_ids(conn, old_source))
        body_group = set(instrument_group_ids(conn, int(body.instrument_id)))
        same_inst = bool(source_group & body_group)
        from_target = False
        if not same_inst and old["new_instrument_id"] is not None:
            target_group = set(instrument_group_ids(conn, int(old["new_instrument_id"])))
            from_target = bool(target_group & body_group)
        if not (same_inst or from_target) or str(old["action_kind"]).upper() != str(body.action_kind or "").strip().upper():
            raise HTTPException(
                status_code=400,
                detail="An action's kind and instrument cannot be changed.",
            )
        payload = body.model_dump()
        if from_target:
            payload["instrument_id"] = old_source
        _require_new_company_isin(old, payload)
        _keep_unchanged_new_company(conn, old, payload)
        body = CorporateActionPreviewRequest(**payload)
    draft = _draft_from(body)
    as_of = ledger_cache.get().as_of
    with _corporate_action_errors():
        conn.execute("BEGIN IMMEDIATE")
        try:
            before_ledger = load_ledger(conn, as_of=as_of)
            if replacing_id is not None:
                saved_id = corp_actions.edit_action(conn, replacing_id, draft)
            else:
                saved_id = corp_actions.create_action(conn, draft)
            after_ledger = load_ledger(conn, as_of=as_of)
            result = corp_actions.preview_from_saved_change(
                conn,
                before_ledger,
                after_ledger,
                action_id=saved_id,
                replaced_action_id=replacing_id,
                pan=pan or None,
            )
        finally:
            conn.execute("ROLLBACK")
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
    as_of = ledger_cache.get().as_of
    with _corporate_action_errors():
        conn.execute("BEGIN IMMEDIATE")
        try:
            before_ledger = load_ledger(conn, as_of=as_of)
            corp_actions.delete_action(conn, action_id)
            after_ledger = load_ledger(conn, as_of=as_of)
            result = corp_actions.preview_from_saved_change(
                conn,
                before_ledger,
                after_ledger,
                action_id=None,
                replaced_action_id=action_id,
                pan=pan or None,
            )
        finally:
            conn.execute("ROLLBACK")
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
    kind: str = Query(default="", max_length=32),
) -> list[InstrumentSearchDto]:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    kind_filter = kind.strip().lower()

    def _search_price(r: sqlite3.Row, effective_kind: str) -> str | None:
        if r["latest_price"] is None:
            return None
        from chavanni.core.tax.fund_class import (
            INDIAN_EQUITY_PRICE_SOURCES,
            LISTING_STATUS_NOT_INDIAN,
        )
        from chavanni.core.tax.fund_class import listing_status as compute_listing_status

        try:
            meta = json.loads(r["metadata"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        if (
            compute_listing_status(
                kind=r["kind"],
                isin=r["isin"],
                metadata=meta if isinstance(meta, dict) else {},
                effective_kind=effective_kind,
                amfi_code=r["amfi_code"],
                currency=r["currency"],
            )
            == LISTING_STATUS_NOT_INDIAN
            and str(r["price_source"] or "") in INDIAN_EQUITY_PRICE_SOURCES
        ):
            return None
        price = Decimal(r["latest_price"])
        if effective_kind == "sgb":
            # The same clean price the holding shows, without the accrued coupon (#22).
            cleaned, _estimated = clean_sgb_exchange_prices(
                r["isin"],
                json.loads(r["metadata"] or "{}"),
                [(date.fromisoformat(r["price_as_of"]), r["price_source"], price, None)],
            )
            price = cleaned[0][0]
        return str(price)

    like = f"%{q.strip()}%"
    qn = q.strip().upper()
    # An old ISIN search finds the linked surviving instrument, one row only.
    aliases = isin_map(conn)
    alias_ids = sorted(
        {
            int(row["id"])
            for code, row in aliases.items()
            if qn and qn in code
        }
    )
    alias_sql = ""
    # Every word must be in the name, in any order: "kotak bank" is Kotak Mahindra Bank.
    words = [f"%{word}%" for word in q.split()] or ["%%"]
    name_sql = " AND ".join("i.name LIKE ?" for _ in words)
    params: list[object] = [*words, like, like, like]
    if alias_ids:
        alias_sql = " OR i.id IN (" + ",".join("?" for _ in alias_ids) + ")"
        params.extend(alias_ids)
    kind_sql = ""
    if kind_filter:
        if kind_filter == "sgb":
            # An SGB ISIN can be stored under equity, ETF, fund or custom; effective kind is SGB.
            kind_sql = " AND i.kind IN ('sgb', 'equity', 'etf', 'mutual_fund', 'custom')"
        elif kind_filter in ("equity", "etf", "mutual_fund"):
            # ETF/ETF-vs-fund-of-funds classification can change a stored market row's kind, so
            # fetch the whole market family and filter on the computed kind below.
            kind_sql = " AND i.kind IN ('equity', 'etf', 'mutual_fund')"
        else:
            kind_sql = " AND i.kind = ?"
            params.append(kind_filter)
    query_sql = f"""
        SELECT i.id, i.kind, i.isin, i.amfi_code, i.ticker, i.exchange, i.name, i.plan_type,
               i.category, i.sub_category, i.currency, i.metadata,
               p.price AS latest_price, p.as_of AS price_as_of, p.source AS price_source
        FROM instruments i
        LEFT JOIN prices p ON p.rowid = (
            SELECT q.rowid FROM prices q
            WHERE q.instrument_id = i.id
              AND (
                  upper(trim(coalesce(i.currency, 'INR'))) = 'INR'
                  OR upper(trim(coalesce(q.currency, 'INR'))) = upper(trim(coalesce(i.currency, 'INR')))
              )
            ORDER BY q.as_of DESC,
                     CASE q.source
                         WHEN 'manual' THEN 4
                         WHEN 'amfi_nav' THEN 3
                         WHEN 'nse_bhavcopy' THEN 3
                         WHEN 'bse_bhavcopy' THEN 3
                         WHEN 'protean_nps_nav' THEN 3
                         WHEN 'mfapi_nifty50_tri' THEN 2
                         ELSE 1
                     END DESC,
                     q.source DESC
            LIMIT 1
        )
        WHERE i.kind != 'benchmark'
          AND NOT EXISTS (
              SELECT 1 FROM instrument_links l
              WHERE l.old_instrument_id = i.id AND l.undone_at IS NULL
          )
          AND (
              ? = '%%' OR ({name_sql}) OR i.isin LIKE ? OR i.ticker LIKE ? OR i.amfi_code LIKE ?
              {alias_sql}
          )
          {kind_sql}
        ORDER BY (CASE WHEN latest_price IS NOT NULL THEN 0 ELSE 1 END), i.name ASC, i.id ASC
        LIMIT ? OFFSET ?
        """
    results: list[InstrumentSearchDto] = []
    chunk_size = 250 if kind_filter else 25
    offset = 0
    while len(results) < 25:
        rows = conn.execute(
            query_sql,
            (like, *params, chunk_size, offset),
        ).fetchall()
        if not rows:
            break
        for r in rows:
            row_kind = _effective_kind_for_row(r)
            if kind_filter and row_kind != kind_filter:
                continue
            results.append(
                InstrumentSearchDto(
                    id=int(r["id"]),
                    kind=row_kind,
                    isin=r["isin"],
                    amfi_code=r["amfi_code"],
                    ticker=r["ticker"],
                    exchange=r["exchange"],
                    name=r["name"],
                    plan_type=r["plan_type"],
                    currency=str(r["currency"] or "INR").strip().upper() or "INR",
                    latest_price=_search_price(r, row_kind),
                )
            )
            if len(results) >= 25:
                break
        if len(rows) < chunk_size:
            break
        offset += chunk_size
    return results


@router.put(
    "/api/instruments/{instrument_id}/price",
    response_model=ManualPriceResponse,
    tags=["portfolio"],
)
def put_manual_instrument_price(
    instrument_id: SqliteId,
    body: ManualPriceRequest,
    request: Request,
    conn: DbDep,
) -> ManualPriceResponse:
    """Save a hand-entered closing price for a holding in its own currency (#332)."""
    from chavanni.core.ledger.mutations import set_manual_price

    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        saved = set_manual_price(conn, int(instrument_id), body.as_of, body.price)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ManualPriceResponse(**saved)


@router.delete(
    "/api/instruments/{instrument_id}/price",
    tags=["portfolio"],
)
def remove_manual_instrument_price(
    instrument_id: SqliteId,
    as_of: str,
    request: Request,
    conn: DbDep,
) -> dict[str, bool]:
    """Delete a hand-entered closing price for a holding on `as_of` (#332)."""
    from chavanni.core.ledger.mutations import delete_manual_price

    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        deleted = delete_manual_price(conn, int(instrument_id), as_of)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"deleted": deleted}
