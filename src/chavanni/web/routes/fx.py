"""REST endpoints for viewing and overriding daily foreign exchange rates (#328)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query, Request

from chavanni.core.feeds.sbi_fx import fx_rate_feed_enabled
from chavanni.core.fx import (
    DEFAULT_QUOTE,
    MIN_FX_DATE,
    SOURCE_MANUAL,
    SOURCE_SBI_BUNDLED,
    SOURCE_SBI_TT_BUY,
    delete_manual_fx_rate,
    has_foreign_trades,
    load_bundled_sbi_usd_rates,
    load_fx_store,
    safe_sbi_source_ref,
    set_manual_fx_rate,
    source_label_for,
    validate_fx_currency,
)
from chavanni.web.auth import require_full_session
from chavanni.web.routes.common import DbDep, get_config
from chavanni.web.schemas import (
    DeleteManualFxRateResponse,
    FxRateEntryDto,
    FxRateLookupDto,
    FxRatesOverviewResponse,
    ManualFxRateRequest,
)

router = APIRouter()


def _parse_iso_date(raw: str) -> date:
    text = raw.strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid date {raw!r}; expected YYYY-MM-DD."
        ) from exc
    if parsed.isoformat() != text:
        raise HTTPException(
            status_code=400, detail=f"Invalid date {raw!r}; expected YYYY-MM-DD."
        )
    if parsed < MIN_FX_DATE:
        raise HTTPException(
            status_code=400,
            detail=f"Date must be {MIN_FX_DATE.isoformat()} or later.",
        )
    return parsed


@router.get("/api/fx-rates", response_model=FxRatesOverviewResponse, tags=["settings"])
def get_fx_rates(
    request: Request,
    conn: DbDep,
    base: str = Query(default="USD", min_length=3, max_length=3),
    as_of: str | None = Query(default=None, max_length=10),
    limit: int = Query(default=15, ge=1, le=200),
) -> FxRatesOverviewResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        clean_base, clean_quote = validate_fx_currency(base, DEFAULT_QUOTE)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    store = load_fx_store(conn, bases=(clean_base,), quote=clean_quote)
    bundled = load_bundled_sbi_usd_rates() if clean_base == "USD" else {}
    bundled_first = min(bundled).isoformat() if bundled else None
    bundled_last = max(bundled).isoformat() if bundled else None

    saved_sbi = store.sbi.get(clean_base, {})
    saved_sbi_last = max(saved_sbi).isoformat() if saved_sbi else None

    lookup_dto: FxRateLookupDto | None = None
    if as_of is not None and as_of.strip():
        target = _parse_iso_date(as_of)
        res = store.lookup(clean_base, target, quote=clean_quote)
        if res is None:
            lookup_dto = FxRateLookupDto(
                base=clean_base,
                quote=clean_quote,
                requested_date=target.isoformat(),
                found=False,
            )
        else:
            lookup_dto = FxRateLookupDto(
                base=res.base,
                quote=res.quote,
                requested_date=res.requested_date.isoformat(),
                found=True,
                as_of=res.as_of.isoformat(),
                rate=str(res.rate),
                source=res.source,
                source_label=res.source_label,
                source_ref=safe_sbi_source_ref(res.source_ref),
                carried_back_days=res.carried_back_days,
            )

    manual_map = store.manual.get(clean_base, {})
    manual_entries = [
        FxRateEntryDto(
            base=clean_base,
            quote=clean_quote,
            as_of=d.isoformat(),
            source=SOURCE_MANUAL,
            source_label=source_label_for(SOURCE_MANUAL),
            rate=str(rate_val),
            source_ref=None,
        )
        for d, (rate_val, _ref) in sorted(manual_map.items(), reverse=True)
    ]

    # Effective recent rates (newest first), combining manual, synced SBI, and bundled SBI.
    all_dates = sorted(
        set(manual_map) | set(saved_sbi) | set(bundled),
        reverse=True,
    )[:limit]
    recent_entries: list[FxRateEntryDto] = []
    for d in all_dates:
        if d in manual_map:
            rate_val, _ = manual_map[d]
            src, ref = SOURCE_MANUAL, None
        elif d in saved_sbi:
            rate_val, ref = saved_sbi[d]
            src = SOURCE_SBI_TT_BUY
        else:
            rate_val, ref = bundled[d]
            src = SOURCE_SBI_BUNDLED
        recent_entries.append(
            FxRateEntryDto(
                base=clean_base,
                quote=clean_quote,
                as_of=d.isoformat(),
                source=src,
                source_label=source_label_for(src),
                rate=str(rate_val),
                source_ref=safe_sbi_source_ref(ref),
            )
        )

    return FxRatesOverviewResponse(
        base=clean_base,
        quote=clean_quote,
        feed_enabled=fx_rate_feed_enabled(conn),
        has_foreign_trades=has_foreign_trades(conn),
        bundled_first_date=bundled_first,
        bundled_last_date=bundled_last,
        bundled_days=len(bundled),
        saved_sbi_days=len(saved_sbi),
        saved_sbi_last_date=saved_sbi_last,
        lookup=lookup_dto,
        manual_rates=manual_entries,
        recent_rates=recent_entries,
    )


@router.put("/api/fx-rates", response_model=FxRateEntryDto, tags=["settings"])
def put_manual_fx_rate(
    body: ManualFxRateRequest,
    request: Request,
    conn: DbDep,
) -> FxRateEntryDto:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    as_of_d = _parse_iso_date(body.as_of)
    try:
        saved = set_manual_fx_rate(conn, base=body.base, as_of=as_of_d, rate=body.rate)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FxRateEntryDto(**saved)


@router.delete(
    "/api/fx-rates/{base}/{as_of}",
    response_model=DeleteManualFxRateResponse,
    tags=["settings"],
)
def remove_manual_fx_rate(
    base: str,
    as_of: str,
    request: Request,
    conn: DbDep,
) -> DeleteManualFxRateResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    as_of_d = _parse_iso_date(as_of)
    try:
        deleted = delete_manual_fx_rate(conn, base=base, as_of=as_of_d)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return DeleteManualFxRateResponse(deleted=deleted)
