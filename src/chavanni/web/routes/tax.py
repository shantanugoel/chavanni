"""Tax, gains, harvesting, classification and income routes."""

from __future__ import annotations

import sqlite3
from decimal import Decimal

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Request,
)
from fastapi.responses import PlainTextResponse, Response

from chavanni.core.analytics.income import compute_income, export_income_csv
from chavanni.core.clock import current_fy_label
from chavanni.core.feeds.lookups import per_holding_lookups_enabled
from chavanni.core.jobs import run_us_price_history_job
from chavanni.core.ledger.cache import LedgerCache
from chavanni.core.ledger.engine import (
    ACQUISITION_EVENTS,
    automatic_fund_class,
    load_ledger,
)
from chavanni.core.ledger.fmv_2018 import USER_SOURCE as FMV_USER_SOURCE
from chavanni.core.ledger.fmv_2018 import (
    clear_user_fmv_2018,
    fmv_2018_source_label,
    fmv_2018_value_allowed,
    format_fmv_value,
    set_user_fmv_2018,
)
from chavanni.core.ledger.isin_history import canonical_instrument_id
from chavanni.core.ledger.listing import (
    set_company_share_batch,
    set_indian_listed,
    set_indian_listed_batch,
)
from chavanni.core.ledger.models import (
    Ledger,
)
from chavanni.core.ledger.mutations import (
    parse_event_decimal,
)
from chavanni.core.ledger.quality import (
    gains_report_quality,
    harvest_suggestion_quality,
    incomplete_row_quality,
    realized_row_quality,
)
from chavanni.core.pans import pan_ids
from chavanni.core.tax.class_override import (
    ClassOverrideError,
    check_overridable,
    clear_user_override,
    preview_override,
    set_user_override,
    user_override,
)
from chavanni.core.tax.foreign import (
    COST_AT_MARKET_RATE,
    ForeignTaxStatus,
    foreign_dividend_payload,
    foreign_gain_payload,
    other_method_payload,
)
from chavanni.core.tax.foreign_assets import (
    ForeignAssetsWorksheet,
    foreign_assets_worksheet,
    foreign_tax_worksheet,
    foreign_worksheets_payload,
)
from chavanni.core.tax.fund_class import BASES
from chavanni.core.tax.gains import (
    LOSS_SET_OFF_RULE_REF,
    LOSS_SET_OFF_RULE_STATUS,
    SPECULATIVE_NOTE,
    SPECULATIVE_RULE_REF,
    SPECULATIVE_RULE_STATUS,
    export_schedule_112a_csv,
    gain_section_totals_display,
    gains_unknown_figures,
    harvest_decimal_text,
    loss_set_off_note,
    realized_gains,
    tax_harvesting,
)
from chavanni.core.tax.pack import build_tax_pack, missing_items
from chavanni.core.tax.residency import set_tax_residency
from chavanni.core.tax.rules import (
    RULES_DISCLAIMER,
    fy_tax_labels,
    rules_payload,
)
from chavanni.web.auth import (
    require_full_session,
)
from chavanni.web.presenters import (
    _event_dto,
    _pan_file_part,
    _pan_id_for,
    _quality_dto,
    _s,
    _safe_filename_part,
    _scope_pan,
    _staleness_limits,
    _validate_fy_param,
)
from chavanni.web.routes.common import (
    DbDep,
    get_config,
    get_ledger_cache,
    track_job,
)
from chavanni.web.schemas import (
    ChangedSaleDto,
    ChangedYearDto,
    ClassPreviewResponse,
    CompanyShareAnswer,
    CompanyShareRequest,
    DividendQuarterDto,
    Fmv2018Request,
    Fmv2018Response,
    ForeignDividendDto,
    ForeignGainDto,
    ForeignTaxDto,
    ForeignWorksheetsResponse,
    GainSectionTotalDto,
    GainsResponse,
    HarvestLeftOutDto,
    HarvestReasonDto,
    HarvestSuggestionDto,
    HarvestWarningDto,
    IncomeEventDto,
    IncomeResponse,
    IncomeRuleNoteDto,
    IncompleteGainRowDto,
    InstrumentClassificationResponse,
    InstrumentIncomeDto,
    InstrumentListingBatchRequest,
    InstrumentListingRequest,
    InstrumentListingResponse,
    MissingPricesRequest,
    MissingPricesResponse,
    MonthlyIncomePointDto,
    OtherMethodDto,
    RealizedGainRowDto,
    SpeculativeGainRowDto,
    SqliteId,
    TaxClassChoiceRequest,
    TaxClassPeriodDto,
    TaxHarvestResponse,
    TaxLabelsResponse,
    TaxResidencyRequest,
    TaxResidencyResponse,
    TaxRuleDto,
)

instrument_router = APIRouter()
router = APIRouter()
income_router = APIRouter()

def _classification_response(ledger: Ledger, instrument_id: int) -> InstrumentClassificationResponse:
    inst = ledger.instruments[instrument_id]
    auto = automatic_fund_class(ledger, instrument_id)
    chosen = user_override(ledger, instrument_id)
    effective = chosen or (auto.before, auto.from_fy2025)
    return InstrumentClassificationResponse(
        instrument_id=instrument_id,
        can_override=inst.effective_kind in ("mutual_fund", "etf"),
        automatic=TaxClassPeriodDto(before_fy2025_26=auto.before, from_fy2025_26=auto.from_fy2025),
        automatic_sources=TaxClassPeriodDto(
            before_fy2025_26=auto.before_source,
            from_fy2025_26=auto.from_fy2025_source,
        ),
        automatic_note=auto.note,
        user_override=(
            TaxClassPeriodDto(before_fy2025_26=chosen[0], from_fy2025_26=chosen[1]) if chosen else None
        ),
        effective=TaxClassPeriodDto(before_fy2025_26=effective[0], from_fy2025_26=effective[1]),
        effective_sources=TaxClassPeriodDto(
            before_fy2025_26="user" if chosen else auto.before_source,
            from_fy2025_26="user" if chosen else auto.from_fy2025_source,
        ),
        classes=list(BASES),
    )


def _classification_ledger(
    conn: sqlite3.Connection, instrument_id: int, ledger_cache: LedgerCache
) -> Ledger:
    ledger = ledger_cache.get()
    if instrument_id not in ledger.instruments:
        exists = conn.execute(
            "SELECT 1 FROM instruments WHERE id = ?", (instrument_id,)
        ).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail="Instrument not found.")
        # #29 keeps only instruments that matter out of the cached ledger; a class can still be
        # read or set for an unheld instrument the catalogue knows.
        return load_ledger(conn, as_of=ledger.as_of, instrument_ids=[instrument_id])
    return ledger


def _canonical_instrument(conn: sqlite3.Connection, instrument_id: int) -> int:
    if conn.execute("SELECT 1 FROM instruments WHERE id = ?", (instrument_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail="Instrument not found.")
    return canonical_instrument_id(conn, int(instrument_id))


def _fmv_response(ledger: Ledger, instrument_id: int) -> Fmv2018Response:
    fmv = ledger.nav_2018.get(instrument_id)
    source = ledger.nav_2018_source.get(instrument_id) if fmv is not None else None
    return Fmv2018Response(
        instrument_id=instrument_id,
        fmv=format_fmv_value(fmv) if fmv is not None else None,
        source=source,
        source_label=fmv_2018_source_label(source),
        entered_by_user=source == FMV_USER_SOURCE,
    )


@instrument_router.get(
    "/api/instruments/{instrument_id}/classification",
    response_model=InstrumentClassificationResponse,
    tags=["tax"],
)
def get_instrument_classification(
    instrument_id: SqliteId, request: Request, conn: DbDep
) -> InstrumentClassificationResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    iid = _canonical_instrument(conn, instrument_id)
    return _classification_response(_classification_ledger(conn, iid, ledger_cache), iid)


@instrument_router.post(
    "/api/instruments/{instrument_id}/classification/preview",
    response_model=ClassPreviewResponse,
    tags=["tax"],
)
def preview_instrument_classification(
    instrument_id: SqliteId,
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    body: TaxClassChoiceRequest | None = None,
) -> ClassPreviewResponse:
    """Which sales change, and by how much, if this choice were saved (no body: back to automatic)."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    iid = _canonical_instrument(conn, instrument_id)
    ledger = _classification_ledger(conn, iid, ledger_cache)
    try:
        preview = preview_override(
            ledger,
            iid,
            (body.before_fy2025_26, body.from_fy2025_26) if body else None,
            pan=pan,
        )
    except ClassOverrideError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ids = pan_ids(conn)
    return ClassPreviewResponse(
        instrument_id=iid,
        unchanged_sales=preview.unchanged_sales,
        other_changed_sales=preview.other_changed_sales,
        sales=[
            ChangedSaleDto(
                pan_id=ids.get(c.pan, ""),
                fy=c.fy,
                sell_event_id=c.sell_event_id,
                lot_id=c.lot_id,
                sell_date=c.sell_date.isoformat(),
                acq_date=c.acq_date.isoformat(),
                units=f"{c.units:.4f}",
                gain=_s(c.gain) or "0.00",
                after_gain=_s(c.after_gain) or "0.00",
                before_class=c.before_class,
                after_class=c.after_class,
                before_term=c.before_term,
                after_term=c.after_term,
                before_section=c.before_section,
                after_section=c.after_section,
                before_tax_rate_pct=_s(c.before_rate_pct, 1),
                after_tax_rate_pct=_s(c.after_rate_pct, 1),
            )
            for c in preview.sales
        ],
        years=[
            ChangedYearDto(
                pan_id=ids.get(y.pan, ""),
                fy=y.fy,
                changed_sales=y.changed_sales,
                estimated_tax_before=_s(y.estimated_tax_before) or "0.00",
                estimated_tax_after=_s(y.estimated_tax_after) or "0.00",
                slab_gain_before=_s(y.slab_gain_before) or "0.00",
                slab_gain_after=_s(y.slab_gain_after) or "0.00",
            )
            for y in preview.years
        ],
    )


@instrument_router.put(
    "/api/instruments/{instrument_id}/classification",
    response_model=InstrumentClassificationResponse,
    tags=["tax"],
)
def put_instrument_classification(
    instrument_id: SqliteId, body: TaxClassChoiceRequest, request: Request, conn: DbDep
) -> InstrumentClassificationResponse:
    """Set your own tax class for a fund. It wins over the automatic class and every price sync."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    iid = _canonical_instrument(conn, instrument_id)
    ledger = _classification_ledger(conn, iid, ledger_cache)
    try:
        check_overridable(ledger, iid)
        set_user_override(conn, iid, body.before_fy2025_26, body.from_fy2025_26)
    except ClassOverrideError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _classification_response(_classification_ledger(conn, iid, ledger_cache), iid)


@instrument_router.delete(
    "/api/instruments/{instrument_id}/classification",
    response_model=InstrumentClassificationResponse,
    tags=["tax"],
)
def delete_instrument_classification(
    instrument_id: SqliteId, request: Request, conn: DbDep
) -> InstrumentClassificationResponse:
    """Go back to the automatic class."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    iid = _canonical_instrument(conn, instrument_id)
    ledger = _classification_ledger(conn, iid, ledger_cache)
    try:
        check_overridable(ledger, iid)
    except ClassOverrideError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_user_override(conn, iid)
    return _classification_response(_classification_ledger(conn, iid, ledger_cache), iid)


@instrument_router.get(
    "/api/instruments/{instrument_id}/fmv-2018",
    response_model=Fmv2018Response,
    tags=["tax"],
)
def get_instrument_fmv_2018(
    instrument_id: SqliteId, request: Request, conn: DbDep
) -> Fmv2018Response:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    iid = _canonical_instrument(conn, instrument_id)
    ledger = _classification_ledger(conn, iid, ledger_cache)
    return _fmv_response(ledger, iid)


@instrument_router.put(
    "/api/instruments/{instrument_id}/fmv-2018",
    response_model=Fmv2018Response,
    tags=["tax"],
)
def put_instrument_fmv_2018(
    instrument_id: SqliteId,
    body: Fmv2018Request,
    request: Request,
    conn: DbDep,
) -> Fmv2018Response:
    """Enter or change your own 31-Jan-2018 value; it survives price syncs and imports."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    iid = _canonical_instrument(conn, instrument_id)
    ledger = _classification_ledger(conn, iid, ledger_cache)
    allowed, reason = fmv_2018_value_allowed(ledger, iid)
    if not allowed:
        raise HTTPException(status_code=400, detail=reason)
    try:
        value = parse_event_decimal("31-Jan-2018 value", body.fmv)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if value < Decimal("0.01"):
        raise HTTPException(
            status_code=400,
            detail="The 31-Jan-2018 value must be at least 0.01 (it cannot round to ₹0.00).",
        )
    set_user_fmv_2018(conn, iid, value)
    return _fmv_response(_classification_ledger(conn, iid, ledger_cache), iid)


@instrument_router.delete(
    "/api/instruments/{instrument_id}/fmv-2018",
    response_model=Fmv2018Response,
    tags=["tax"],
)
def delete_instrument_fmv_2018(
    instrument_id: SqliteId, request: Request, conn: DbDep
) -> Fmv2018Response:
    """Remove the value you entered, falling back to any stored or official value."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    iid = _canonical_instrument(conn, instrument_id)
    _classification_ledger(conn, iid, ledger_cache)
    clear_user_fmv_2018(conn, iid)
    return _fmv_response(_classification_ledger(conn, iid, ledger_cache), iid)


@instrument_router.put(
    "/api/instruments/listing/batch",
    response_model=list[InstrumentListingResponse],
    tags=["tax"],
)
def put_instruments_listing_batch(
    body: InstrumentListingBatchRequest, request: Request, conn: DbDep
) -> list[InstrumentListingResponse]:
    """Save 'Is this listed in India?' answers for multiple shares or ETFs at once (#327)."""
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    pairs = [
        (_canonical_instrument(conn, item.instrument_id), item.indian_listed)
        for item in body.answers
    ]
    try:
        saved = set_indian_listed_batch(conn, pairs)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if any(r["indian_listed"] is True for r in saved):
        from chavanni.web.routes.common import schedule_price_refresh_if_needed

        schedule_price_refresh_if_needed(cfg, conn)
    return [
        InstrumentListingResponse(
            instrument_id=r["instrument_id"],
            name=r["name"],
            isin=r["isin"],
            ticker=r["ticker"],
            indian_listed=r["indian_listed"],
            listing_status=r["listing_status"],
        )
        for r in saved
    ]


@instrument_router.put(
    "/api/instruments/{instrument_id}/listing",
    response_model=InstrumentListingResponse,
    tags=["tax"],
)
def put_instrument_listing(
    instrument_id: SqliteId,
    body: InstrumentListingRequest,
    request: Request,
    conn: DbDep,
) -> InstrumentListingResponse:
    """Save or clear the 'Is this listed in India?' answer for one share or ETF (#327)."""
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    iid = _canonical_instrument(conn, instrument_id)
    try:
        res = set_indian_listed(conn, iid, body.indian_listed)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if res["indian_listed"] is True:
        from chavanni.web.routes.common import schedule_price_refresh_if_needed

        schedule_price_refresh_if_needed(cfg, conn)
    return InstrumentListingResponse(
        instrument_id=res["instrument_id"],
        name=res["name"],
        isin=res["isin"],
        ticker=res["ticker"],
        indian_listed=res["indian_listed"],
        listing_status=res["listing_status"],
    )


@instrument_router.put(
    "/api/instruments/company-share/batch",
    response_model=list[CompanyShareAnswer],
    tags=["tax"],
)
def put_company_share_answers(
    body: CompanyShareRequest, request: Request, conn: DbDep
) -> list[CompanyShareAnswer]:
    """Save whether foreign holdings are company shares, or ETFs or funds."""
    require_full_session(request, conn, get_config(request))
    answers = [
        (_canonical_instrument(conn, item.instrument_id), item.company_share)
        for item in body.answers
    ]
    try:
        set_company_share_batch(conn, answers)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return [CompanyShareAnswer(instrument_id=iid, company_share=answer) for iid, answer in answers]


@router.put("/api/tax/residency", response_model=TaxResidencyResponse, tags=["tax"])
def put_tax_residency(
    body: TaxResidencyRequest, request: Request, conn: DbDep
) -> TaxResidencyResponse:
    """Save or clear whether a person was resident and ordinarily resident in one tax year."""
    require_full_session(request, conn, get_config(request))
    pan = _scope_pan(conn, body.pan_id, required=True)
    fy = _validate_fy_param(body.fy)
    set_tax_residency(conn, pan, fy, body.resident_ordinarily)
    return TaxResidencyResponse(
        pan_id=body.pan_id, fy=fy, resident_ordinarily=body.resident_ordinarily
    )


def _foreign_tax_dto(status: ForeignTaxStatus | None) -> ForeignTaxDto | None:
    if status is None:
        return None
    return ForeignTaxDto(residency=status.residency, disclaimer=status.disclaimer)


def _foreign_assets(cache: LedgerCache, fy: str, pan: str) -> ForeignAssetsWorksheet | None:
    book, native = cache.get_with_native()
    if native is None:
        return None
    return cache.derived(
        book,
        ("foreign_assets", fy, pan),
        lambda: foreign_assets_worksheet(book, native, fy, pan, cache.replay(book)),
    )


@router.get(
    "/api/tax/foreign-worksheets", response_model=ForeignWorksheetsResponse, tags=["tax"]
)
def get_foreign_worksheets(
    request: Request,
    response: Response,
    conn: DbDep,
    fy: str = Query(default_factory=current_fy_label),
    pan_id: str | None = Query(default=None),
) -> ForeignWorksheetsResponse:
    """Schedule FA table A3 by calendar year, and foreign tax by country, for one person."""
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, get_config(request))
    pan = _scope_pan(conn, pan_id, required=True)
    clean_fy = _validate_fy_param(fy)
    ledger = ledger_cache.get()
    income = compute_income(ledger, clean_fy, pan=pan, replay=ledger_cache.replay(ledger))
    response.headers["Cache-Control"] = "no-store"
    return ForeignWorksheetsResponse.model_validate(
        foreign_worksheets_payload(
            clean_fy, _foreign_assets(ledger_cache, clean_fy, pan), foreign_tax_worksheet(income)
        )
    )


@router.post(
    "/api/tax/foreign-worksheets/prices", response_model=MissingPricesResponse, tags=["tax"]
)
def fetch_missing_foreign_prices(
    body: MissingPricesRequest, request: Request, conn: DbDep
) -> MissingPricesResponse:
    """Ask Yahoo Finance again for the price history of the shares with missing days."""
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, body.pan_id, required=True)
    fy = _validate_fy_param(body.fy)
    sheet = _foreign_assets(get_ledger_cache(request), fy, pan)
    if sheet is None or not sheet.price_instrument_ids:
        return MissingPricesResponse(asked=0, prices_saved=0, message=None)
    if not per_holding_lookups_enabled(conn):
        return MissingPricesResponse(
            asked=0,
            prices_saved=0,
            message=(
                "Per-holding price lookups are off, so Yahoo Finance wasn't asked. Turn them on in "
                "Settings, or enter the prices by hand."
            ),
        )
    try:
        with track_job(request):
            summary = run_us_price_history_job(cfg, sheet.price_instrument_ids).summary
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    failed = [str(t) for t in summary.get("failed_tickers") or ()]
    message = None
    if summary.get("skipped"):
        message = str(summary["reason"])
    elif failed:
        message = f"Yahoo Finance gave no prices for {', '.join(failed)}."
    return MissingPricesResponse(
        asked=0 if summary.get("skipped") else len(sheet.price_instrument_ids),
        prices_saved=int(str(summary.get("prices_upserted") or 0)),
        message=message,
    )


@router.get("/api/tax-labels", response_model=TaxLabelsResponse, tags=["tax"])
def get_tax_labels(
    request: Request,
    conn: DbDep,
    fy: str = Query(default_factory=current_fy_label),
) -> TaxLabelsResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    clean_fy = _validate_fy_param(fy)
    labels = fy_tax_labels(clean_fy)
    return TaxLabelsResponse(
        fy=labels.fy,
        rule_version=labels.rule_version,
        status=labels.status,
        rule_ref=labels.rule_ref,
        rules_disclaimer=RULES_DISCLAIMER,
        stcg_111a_label=labels.stcg_111a_label,
        stcg_111a_rate_label=labels.stcg_111a_rate_label,
        stcg_111a_note=labels.stcg_111a_note,
        ltcg_112a_label=labels.ltcg_112a_label,
        ltcg_112a_rate_label=labels.ltcg_112a_rate_label,
        ltcg_112a_exemption_label=labels.ltcg_112a_exemption_label,
        ltcg_112a_note=labels.ltcg_112a_note,
        ltcg_112_label=labels.ltcg_112_label,
        ltcg_112_rate_label=labels.ltcg_112_rate_label,
        ltcg_112_note=labels.ltcg_112_note,
        debt_50aa_label=labels.debt_50aa_label,
        debt_50aa_note=labels.debt_50aa_note,
    )


@router.get("/api/gains", response_model=GainsResponse, tags=["tax"])
def get_gains(
    request: Request,
    conn: DbDep,
    fy: str = Query(default_factory=current_fy_label),
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
) -> GainsResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id, required=True)
    clean_fy = _validate_fy_param(fy)
    ledger = ledger_cache.get()
    key = ("gains", clean_fy, pan, bucket)

    def build() -> GainsResponse:
        replay = ledger_cache.replay(ledger)
        rep = realized_gains(ledger, clean_fy, pan, replay=replay, bucket=bucket)
        full_rep = rep if rep.rows_filter == "all" else realized_gains(ledger, clean_fy, pan, replay=replay)
        pack_income = compute_income(ledger, clean_fy, pan=pan, replay=replay)
        g_pan_id = _pan_id_for(ledger, pan)
        gains_q = gains_report_quality(ledger, full_rep, pan_id=g_pan_id, tax=False)
        tax_q = gains_report_quality(ledger, full_rep, pan_id=g_pan_id, tax=True)
        unknown_figures = gains_unknown_figures(
            full_rep, gains_quality_state=gains_q.state, tax_quality_state=tax_q.state
        )
        foreign_assets = _foreign_assets(ledger_cache, clean_fy, pan)
        pack_missing = missing_items(
            ledger,
            full_rep,
            pack_income,
            tax_quality=tax_q,
            gains_quality=gains_q,
            foreign_assets=foreign_assets,
        )
        section_totals = gain_section_totals_display(full_rep, unknown_figures)
        employee_lot_ids = {
            r.foreign.origin_event_id
            for r in rep.rows
            if r.foreign is not None and r.foreign.cost_basis != COST_AT_MARKET_RATE
        }
        edit_ids = {r.edit_event_id for r in rep.incomplete_rows} | employee_lot_ids
        lot_events = (
            {
                ev.id: ledger.settlement_remainders.get(ev.id, ev)
                for ev in ledger.events
                if ev.event_type in ACQUISITION_EVENTS or ev.id in edit_ids
            }
            if edit_ids
            else {}
        )
        return GainsResponse(
            fy=rep.fy,
            pan=rep.pan,
            slab_includes_foreign=any(
                r.foreign is not None and r.section == "SLAB" for r in full_rep.rows
            ),
            rows=[
                RealizedGainRowDto(
                    sell_event_id=r.sell_event_id,
                    lot_id=r.lot_id,
                    account_label=r.account_label,
                    instrument_id=r.instrument_id,
                    instrument_name=r.instrument_name,
                    isin=r.isin,
                    kind=r.kind,
                    scheme_basis=r.scheme_basis,
                    scheme_basis_source=r.basis_source,
                    acq_date=r.acq_date.isoformat(),
                    sell_date=r.sell_date.isoformat(),
                    holding_days=r.holding_days,
                    holding_from=r.holding_from.isoformat(),
                    units=f"{r.units:.4f}",
                    actual_cost=_s(r.actual_cost) or "0.00",
                    fmv_2018_total=_s(r.fmv_2018_total),
                    grandfathered=r.grandfathered,
                    cost_of_acquisition=_s(r.cost_of_acquisition) or "0.00",
                    sale_consideration=_s(r.sale_consideration) or "0.00",
                    transfer_expenses=_s(r.transfer_expenses) or "0.00",
                    stt=_s(r.stt) or "0.00",
                    gain=_s(r.gain) or "0.00",
                    term=r.term,
                    section=r.section,
                    tax_rate_pct=_s(r.tax_rate_pct, 1),
                    rule_version=r.rule_version,
                    rule_ids=list(r.rule_ids),
                    section_label=r.section_label or r.section,
                    rules=[TaxRuleDto(**item) for item in rules_payload(r.rule_ids, rep.fy)],
                    cost_source=r.cost_source,
                    assumptions=list(r.assumptions),
                    rule_evidence=r.rule_evidence,
                    unsupported=r.unsupported,
                    upper_limit=r.upper_limit,
                    unsupported_note=r.unsupported_note,
                    loss_not_set_off=r.loss_not_set_off,
                    rule_note=r.rule_note,
                    fmv_2018_source=r.fmv_2018_source,
                    bonus_stripping_loss_ignored=_s(r.bonus_stripping_loss_ignored) or "0.00",
                    bonus_stripping_cost_adjustment=_s(r.bonus_stripping_cost_adjustment) or "0.00",
                    bonus_stripping_unallocated_loss=(
                        _s(r.bonus_stripping_unallocated_loss) or "0.00"
                    ),
                    bonus_stripping_note=r.bonus_stripping_note,
                    quality=_quality_dto(
                        realized_row_quality(ledger, r, pan_id=g_pan_id),
                        pan_id=g_pan_id,
                        instrument_id=r.instrument_id,
                    ),
                    foreign=(
                        ForeignGainDto(
                            **foreign_gain_payload(r.foreign),
                            lot_event=(
                                _event_dto(ledger, lot_events[r.foreign.origin_event_id])
                                if r.foreign.origin_event_id in employee_lot_ids
                                and r.foreign.origin_event_id in lot_events
                                else None
                            ),
                        )
                        if r.foreign is not None
                        else None
                    ),
                )
                for r in rep.rows
            ],
            incomplete_rows=[
                IncompleteGainRowDto(
                    sell_event_id=r.sell_event_id,
                    lot_id=r.lot_id,
                    event_id=(
                        r.edit_event_id
                        if r.edit_event_id is not None and r.edit_event_id > 0
                        else None
                    ),
                    account_label=r.account_label,
                    instrument_id=r.instrument_id,
                    instrument_name=r.instrument_name,
                    isin=r.isin,
                    kind=r.kind,
                    scheme_basis=r.scheme_basis,
                    scheme_basis_source=r.basis_source,
                    acq_date=r.acq_date.isoformat() if r.acq_date else None,
                    sell_date=r.sell_date.isoformat(),
                    holding_days=r.holding_days,
                    units=f"{r.units:.4f}" if r.units is not None else None,
                    actual_cost=_s(r.actual_cost),
                    sale_consideration=_s(r.sale_consideration),
                    gain=_s(getattr(r, "gain", None)),
                    figures_note=r.figures_note,
                    transfer_expenses=_s(r.transfer_expenses) or "0.00",
                    stt=_s(r.stt) or "0.00",
                    term=r.term,
                    section=r.section,
                    tax_rate_pct=_s(r.tax_rate_pct, 1),
                    status=r.status,
                    quality_reasons=list(r.reasons),
                    quality_note=r.note,
                    rule_ids=list(r.rule_ids),
                    section_label=r.section_label,
                    rules=[TaxRuleDto(**item) for item in rules_payload(r.rule_ids, rep.fy)],
                    cost_source=r.cost_source,
                    assumptions=list(r.assumptions),
                    rule_evidence=r.rule_evidence,
                    unsupported=r.unsupported,
                    upper_limit=r.upper_limit,
                    unsupported_note=r.unsupported_note,
                    lot_event=(
                        _event_dto(ledger, lot_events[r.edit_event_id])
                        if r.edit_event_id in lot_events
                        else None
                    ),
                    needs_employer_value=r.needs_employer_value,
                    quality=_quality_dto(
                        incomplete_row_quality(r, pan_id=g_pan_id, pan=pan),
                        pan_id=g_pan_id,
                        instrument_id=r.instrument_id,
                    ),
                )
                for r in rep.incomplete_rows
            ],
            speculative_rows=[
                SpeculativeGainRowDto(
                    buy_event_id=r.buy_event_id,
                    sell_event_id=r.sell_event_id,
                    account_label=r.account_label,
                    instrument_id=r.instrument_id,
                    instrument_name=r.instrument_name,
                    isin=r.isin,
                    kind=r.kind,
                    scheme_basis=r.scheme_basis,
                    scheme_basis_source=r.basis_source,
                    buy_date=r.buy_date.isoformat(),
                    sell_date=r.sell_date.isoformat(),
                    units=f"{r.units:.4f}",
                    buy_amount=_s(r.buy_amount) or "0.00",
                    buy_fees=_s(r.buy_fees) or "0.00",
                    buy_stt=_s(r.buy_stt) or "0.00",
                    sale_amount=_s(r.sale_amount) or "0.00",
                    sale_fees=_s(r.sale_fees) or "0.00",
                    sale_stt=_s(r.sale_stt) or "0.00",
                    gain=_s(r.gain) or "0.00",
                    rule_ids=list(r.rule_ids),
                    section_label=r.section_label,
                    rules=[TaxRuleDto(**item) for item in rules_payload(r.rule_ids, rep.fy)],
                    cost_source=r.cost_source,
                    assumptions=list(r.assumptions),
                    rule_evidence=r.rule_evidence,
                )
                for r in rep.speculative_rows
            ],
            speculative_gain=_s(rep.speculative_gain) or "0.00",
            speculative_rows_count=rep.speculative_rows_count,
            speculative_rule_status=SPECULATIVE_RULE_STATUS,
            speculative_rule_ref=SPECULATIVE_RULE_REF,
            speculative_note=SPECULATIVE_NOTE,
            loss_set_off_rule_status=LOSS_SET_OFF_RULE_STATUS,
            loss_set_off_rule_ref=LOSS_SET_OFF_RULE_REF,
            loss_set_off_note=loss_set_off_note(rep.fy),
            excluded_sales_count=rep.excluded_sales_count,
            totals_complete=rep.totals_complete,
            guessed_class_count=rep.guessed_class_count,
            stcg_111a_gain=_s(rep.stcg_111a_gain) or "0.00",
            stcg_slab_gain=_s(rep.stcg_slab_gain) or "0.00",
            ltcg_112a_gain=_s(rep.ltcg_112a_gain) or "0.00",
            ltcg_112_gain=_s(rep.ltcg_112_gain) or "0.00",
            exempt_gain=_s(rep.exempt_gain) or "0.00",
            ltcg_112a_exemption_limit=_s(rep.ltcg_112a_exemption_limit) or "125000.00",
            ltcg_112a_exemption_used=_s(rep.ltcg_112a_exemption_used) or "0.00",
            ltcg_112a_exemption_left=_s(rep.ltcg_112a_exemption_left) or "0.00",
            ltcg_112a_taxable=_s(rep.ltcg_112a_taxable) or "0.00",
            ltcg_112a_headroom=(_s(rep.ltcg_112a_headroom) or "0.00") if rep.totals_complete else None,
            estimate_note=rep.estimate_note,
            estimate_leaves_out=list(rep.estimate_leaves_out),
            exemption_order_rule_ids=list(rep.exemption_order_rule_ids),
            exemption_order_rules=[
                TaxRuleDto(**item) for item in rules_payload(rep.exemption_order_rule_ids, rep.fy)
            ],
            exemption_order_rule_evidence=rep.exemption_order_rule_evidence,
            exemption_order_note=rep.exemption_order_note,
            rules_disclaimer=RULES_DISCLAIMER,
            estimated_stcg_111a_tax=_s(rep.estimated_stcg_111a_tax) or "0.00",
            estimated_ltcg_112a_tax=_s(rep.estimated_ltcg_112a_tax) or "0.00",
            estimated_ltcg_112_tax=_s(rep.estimated_ltcg_112_tax) or "0.00",
            estimated_total_tax=_s(rep.estimated_total_tax) or "0.00",
            tax_pack_complete=not pack_missing,
            tax_pack_missing_count=len(pack_missing),
            foreign_worksheets=foreign_assets is not None or rep.foreign_tax is not None,
            unknown_figures=list(unknown_figures),
            section_totals=[
                GainSectionTotalDto(
                    section=t.section,
                    section_label=t.section_label,
                    tax_rate_pct=None if t.tax_rate_pct is None else _s(t.tax_rate_pct, 1),
                    rate_label=t.rate_label,
                    sale_consideration=_s(t.sale_consideration),
                    cost_of_acquisition=_s(t.cost_of_acquisition),
                    transfer_expenses=_s(t.transfer_expenses),
                    gain=_s(t.gain),
                    rows_count=t.rows_count,
                )
                for t in section_totals
            ],
            rows_filter=rep.rows_filter,
            gains_quality=_quality_dto(gains_q, pan_id=g_pan_id),
            tax_quality=_quality_dto(tax_q, pan_id=g_pan_id),
            foreign_tax=_foreign_tax_dto(rep.foreign_tax),
            other_method=(
                OtherMethodDto(**other_method_payload(rep.other_method))
                if rep.other_method is not None
                else None
            ),
        )

    return ledger_cache.derived(ledger, key, build)


@router.get("/api/gains/schedule-112a.csv", tags=["tax"])
def get_schedule_112a_csv(
    request: Request,
    conn: DbDep,
    fy: str = Query(default_factory=current_fy_label),
    pan_id: str | None = Query(default=None),
) -> PlainTextResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id, required=True)
    clean_fy = _validate_fy_param(fy)
    ledger = ledger_cache.get()
    rep = realized_gains(ledger, clean_fy, pan, replay=ledger_cache.replay(ledger))
    csv_text = export_schedule_112a_csv(rep)
    safe_pan = _pan_file_part(conn, pan)
    safe_fy = _safe_filename_part(clean_fy)
    sample_part = "sample_" if cfg.sample_mode else ""
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="schedule_112a_{sample_part}{safe_pan}_{safe_fy}.csv"',
            # Sales left out of the totals because a cost or purchase date is unknown.
            "X-Chavanni-Excluded-Sales": str(rep.excluded_sales_count),
        },
    )


@router.get("/api/tax-pack.zip", tags=["tax"])
def get_tax_pack(
    request: Request,
    conn: DbDep,
    fy: str = Query(default_factory=current_fy_label),
    pan_id: str | None = Query(default=None),
) -> Response:
    """One year-end tax pack zip for a PAN and FY; one ledger load and one replay for every file."""
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id, required=True)
    clean_fy = _validate_fy_param(fy)
    ledger = ledger_cache.get()
    replay = ledger_cache.replay(ledger)
    gains = realized_gains(ledger, clean_fy, pan, replay=replay)
    income = compute_income(ledger, clean_fy, pan=pan, replay=replay)
    result = build_tax_pack(
        ledger=ledger,
        gains=gains,
        income=income,
        foreign_assets=_foreign_assets(ledger_cache, clean_fy, pan),
    )
    return Response(
        content=result.zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{result.filename}"',
            "Cache-Control": "no-store",
            "X-Chavanni-Pack-Status": "complete" if result.complete else f"incomplete:{result.missing_count}",
        },
    )


@router.get("/api/gains/harvest", response_model=TaxHarvestResponse, tags=["tax"])
def get_tax_harvest(
    request: Request,
    conn: DbDep,
    fy: str = Query(default_factory=current_fy_label),
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
) -> TaxHarvestResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id, required=True)
    clean_fy = _validate_fy_param(fy)
    ledger = ledger_cache.get()
    staleness = _staleness_limits(conn, cfg)

    def key_check():
        return (
            "harvest",
            clean_fy,
            pan,
            bucket,
            tuple(sorted(_staleness_limits(conn, cfg).items())),
        )

    key = ("harvest", clean_fy, pan, bucket, tuple(sorted(staleness.items())))

    def build() -> TaxHarvestResponse:
        replay = ledger_cache.replay(ledger)
        res = tax_harvesting(ledger, clean_fy, pan, replay=replay, bucket=bucket)
        h_pan_id = _pan_id_for(ledger, pan)
        h_gains = realized_gains(ledger, clean_fy, pan, replay=replay)

        def _map_suggestion(c) -> HarvestSuggestionDto:
            return HarvestSuggestionDto(
                account_id=c.account_id,
                account_label=c.account_label,
                instrument_id=c.instrument_id,
                instrument_name=c.instrument_name,
                isin=c.isin,
                kind=c.kind,
                scheme_basis=c.scheme_basis,
                scheme_basis_source=c.scheme_basis_source,
                sale_date=c.sale_date.isoformat(),
                price=harvest_decimal_text(c.price, 2),
                price_date=c.price_date.isoformat(),
                sale_amount=_s(c.sale_amount) or "0.00",
                units=harvest_decimal_text(c.units, 4),
                short_term_gain=_s(c.short_term_gain) or "0.00",
                long_term_gain=_s(c.long_term_gain) or "0.00",
                total_gain=_s(c.total_gain) or "0.00",
                bonus_stripping_adjustment=_s(c.bonus_stripping_adjustment) or "0.00",
                bonus_stripping_note=c.bonus_stripping_note,
                warnings=[
                    HarvestWarningDto(code=w.code, message=w.message) for w in c.warnings
                ],
                rule_notes=list(c.rule_notes),
                rule_ids=list(c.rule_ids),
                rules=[TaxRuleDto(**item) for item in rules_payload(c.rule_ids, res.fy)],
                rule_evidence=c.rule_evidence,
                assumptions=list(c.assumptions),
                section_labels=list(c.section_labels),
                quality=_quality_dto(
                    harvest_suggestion_quality(
                        ledger, c, pan_id=h_pan_id, staleness_days=staleness
                    ),
                    pan_id=h_pan_id,
                    instrument_id=c.instrument_id,
                ),
            )

        def _map_left_out(e) -> HarvestLeftOutDto:
            return HarvestLeftOutDto(
                account_id=e.account_id,
                account_label=e.account_label,
                instrument_id=e.instrument_id,
                instrument_name=e.instrument_name,
                isin=e.isin,
                kind=e.kind,
                units=harvest_decimal_text(e.units, 4),
                reasons=[
                    HarvestReasonDto(code=r.code, message=r.message) for r in e.reasons
                ],
                locked_units=harvest_decimal_text(e.locked_units, 4),
                unlocks_on=e.unlocks_on.isoformat() if e.unlocks_on else None,
                unlocks_last_on=(
                    e.unlocks_last_on.isoformat() if e.unlocks_last_on else None
                ),
            )

        return TaxHarvestResponse(
            fy=res.fy,
            pan=res.pan,
            ltcg_112a_realized=_s(res.ltcg_112a_realized) or "0.00",
            ltcg_112a_limit=_s(res.ltcg_112a_limit) or "125000.00",
            ltcg_112a_headroom=(_s(res.ltcg_112a_headroom) or "0.00") if res.totals_complete else None,
            estimate_note=res.estimate_note,
            estimate_leaves_out=list(res.estimate_leaves_out),
            exemption_order_rule_ids=list(res.exemption_order_rule_ids),
            exemption_order_rules=[
                TaxRuleDto(**item)
                for item in rules_payload(res.exemption_order_rule_ids, res.fy)
            ],
            exemption_order_rule_evidence=res.exemption_order_rule_evidence,
            exemption_order_note=res.exemption_order_note,
            rules_disclaimer=RULES_DISCLAIMER,
            stcg_realized=_s(res.stcg_realized) or "0.00",
            excluded_sales_count=res.excluded_sales_count,
            totals_complete=res.totals_complete,
            headroom_note=res.headroom_note,
            gain_suggestions=[_map_suggestion(c) for c in res.gain_suggestions],
            loss_suggestions=[_map_suggestion(c) for c in res.loss_suggestions],
            left_out=[_map_left_out(e) for e in res.left_out],
            loss_offset_note=res.loss_offset_note,
            option_note=res.option_note,
            separate_lists_note=res.separate_lists_note,
            year_note=res.year_note,
            rows_filter=res.rows_filter,
            quality=_quality_dto(
                gains_report_quality(
                    ledger, h_gains, pan_id=h_pan_id, tax=True, figure="harvesting"
                ),
                pan_id=h_pan_id,
            ),
        )

    return ledger_cache.derived(ledger, key, build, key_check=key_check)


@income_router.get("/api/income", response_model=IncomeResponse, tags=["tax"])
def get_income(
    request: Request,
    conn: DbDep,
    fy: str = Query(default_factory=current_fy_label),
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
) -> IncomeResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    clean_fy = _validate_fy_param(fy)
    ledger = ledger_cache.get()
    key = ("income", clean_fy, pan, bucket)

    def build() -> IncomeResponse:
        rep = compute_income(
            ledger, clean_fy, pan=pan or None, bucket=bucket, replay=ledger_cache.replay(ledger)
        )
        return IncomeResponse(
            fy=rep.fy,
            foreign_tax=_foreign_tax_dto(rep.foreign_tax),
            pan=rep.pan,
            total_income=_s(rep.total_income),
            taxable_dividend=_s(rep.taxable_dividend),
            exempt_dividend=_s(rep.exempt_dividend),
            taxable_interest=_s(rep.taxable_interest),
            exempt_interest=_s(rep.exempt_interest),
            not_verified=rep.not_verified,
            dividend_115bbda_taxable=_s(rep.dividend_115bbda_taxable) or "0.00",
            rule_notes=[
                IncomeRuleNoteDto(
                    section=n.section,
                    status=n.status,
                    note=n.note,
                    rule_ids=list(n.rule_ids),
                    rules=[TaxRuleDto(**item) for item in rules_payload(n.rule_ids, rep.fy)],
                )
                for n in rep.rule_notes
            ],
            monthly_series=[
                MonthlyIncomePointDto(
                    month_key=m.month_key,
                    label=m.label,
                    taxable_dividend=_s(m.taxable_dividend),
                    exempt_dividend=_s(m.exempt_dividend),
                    taxable_interest=_s(m.taxable_interest),
                    exempt_interest=_s(m.exempt_interest),
                    total=_s(m.total),
                    unknown_interest=_s(m.unknown_interest) or "0.00",
                )
                for m in rep.monthly_series
            ],
            by_instrument=[
                InstrumentIncomeDto(
                    instrument_id=r.instrument_id,
                    instrument_name=r.instrument_name,
                    isin=r.isin,
                    kind=r.kind,
                    events_count=r.events_count,
                    total_amount=_s(r.total_amount),
                    taxable_amount=_s(r.taxable_amount),
                    exempt_amount=_s(r.exempt_amount),
                    quality=_quality_dto(r.quality, pan_id=_pan_id_for(ledger, pan) if pan else None),
                    unknown_interest=_s(r.unknown_interest) or "0.00",
                )
                for r in rep.by_instrument
            ],
            events=[
                IncomeEventDto(
                    event_id=e.event_id,
                    trade_date=e.trade_date.isoformat(),
                    event_type=e.event_type,
                    instrument_id=e.instrument_id,
                    instrument_name=e.instrument_name,
                    isin=e.isin,
                    kind=e.kind,
                    account_label=e.account_label,
                    owner_pan=e.owner_pan,
                    amount=_s(e.amount),
                    currency=e.currency,
                    native_amount=_s(e.native_amount),
                    foreign_tax_withheld=_s(e.foreign_tax_withheld),
                    dividend_tax_date=e.dividend_tax_date,
                    dividend_tax_country=e.dividend_tax_country,
                    taxable_amount=_s(e.taxable_amount),
                    exempt_amount=_s(e.exempt_amount),
                    tax_bucket=e.tax_bucket,
                    rule_section=e.rule_section,
                    rule_status=e.rule_status,
                    rule_ids=list(e.rule_ids),
                    rule_evidence=e.rule_evidence,
                    rules=[TaxRuleDto(**item) for item in rules_payload(e.rule_ids, rep.fy)],
                    assumptions=list(e.assumptions),
                    rule_version=e.rule_version,
                    quality=_quality_dto(e.quality, pan_id=_pan_id_for(ledger, pan) if pan else None),
                    foreign=(
                        ForeignDividendDto(**foreign_dividend_payload(e.foreign))
                        if e.foreign is not None
                        else None
                    ),
                )
                for e in rep.events
            ],
            quality=_quality_dto(rep.quality, pan_id=_pan_id_for(ledger, pan) if pan else None),
            unknown_interest=_s(rep.unknown_interest) or "0.00",
            rule_version=rep.rule_version,
            total_dividend=_s(rep.total_dividend),
            gross_interest=_s(rep.gross_interest),
            epf_taxable_interest=_s(rep.epf_taxable_interest),
            epf_exempt_interest=_s(rep.epf_exempt_interest),
            epf_unknown_interest=_s(rep.epf_unknown_interest) or "0.00",
            sgb_interest=_s(rep.sgb_interest) or "0.00",
            ppf_interest=_s(rep.ppf_interest) or "0.00",
            other_interest=_s(rep.other_interest) or "0.00",
            dividend_quarters=[
                DividendQuarterDto(
                    quarter=q.quarter,
                    label=q.label,
                    start_date=q.start_date.isoformat(),
                    end_date=q.end_date.isoformat(),
                    taxable_dividend=_s(q.taxable_dividend),
                    exempt_dividend=_s(q.exempt_dividend),
                    total_dividend=_s(q.total_dividend),
                )
                for q in rep.dividend_quarters
            ],
            dividend_quarter_basis=rep.dividend_quarter_basis,
            dividend_period_rule_ids=list(rep.dividend_period_rule_ids),
            rules_disclaimer=RULES_DISCLAIMER,
        )

    return ledger_cache.derived(ledger, key, build)


@income_router.get("/api/income.csv", tags=["tax"])
def get_income_csv(
    request: Request,
    conn: DbDep,
    fy: str = Query(default_factory=current_fy_label),
    pan_id: str | None = Query(default=None),
) -> PlainTextResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    clean_fy = _validate_fy_param(fy)
    ledger = ledger_cache.get()
    rep = compute_income(
        ledger, clean_fy, pan=pan or None, replay=ledger_cache.replay(ledger)
    )
    safe_pan = _pan_file_part(conn, pan or None)
    safe_fy = _safe_filename_part(clean_fy)
    sample_part = "sample_" if cfg.sample_mode else ""
    return PlainTextResponse(
        content=export_income_csv(rep),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="income_{sample_part}{safe_pan}_{safe_fy}.csv"'
        },
    )
