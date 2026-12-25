"""Analytics routes."""

from __future__ import annotations

from datetime import date

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Request,
)

from chavanni.core.analytics.lookthrough import compute_look_through, lookthrough_payload
from chavanni.core.ledger.engine import compute_holdings
from chavanni.web.auth import (
    require_full_session,
)
from chavanni.web.presenters import (
    _pan_id_for,
    _scope_pan,
    _staleness_limits,
)
from chavanni.web.routes.common import (
    DbDep,
    get_config,
    get_ledger_cache,
    table_stamp,
)
from chavanni.web.schemas import (
    LookThroughResponse,
)

router = APIRouter()


@router.get("/api/analytics/look-through", response_model=LookThroughResponse, tags=["analytics"])
def get_look_through(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    bucket: str = Query(default="all"),
    as_of: str | None = Query(default=None),
) -> LookThroughResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    if as_of is not None:
        try:
            eff_date = date.fromisoformat(as_of.strip()[:10])
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail="Invalid as_of date; expected YYYY-MM-DD."
            ) from exc
        ledger = ledger_cache.get(eff_date)
    else:
        ledger = ledger_cache.get()
    staleness = _staleness_limits(conn, cfg)

    def key_check():
        return (
            "look-through",
            ledger.as_of.isoformat(),
            pan,
            bucket,
            tuple(sorted(_staleness_limits(conn, cfg).items())),
            table_stamp(conn, ("app_settings",)),
        )

    key = (
        "look-through",
        ledger.as_of.isoformat(),
        pan,
        bucket,
        tuple(sorted(staleness.items())),
        table_stamp(conn, ("app_settings",)),
    )

    def build() -> LookThroughResponse:
        rep = ledger_cache.replay(ledger)
        holdings_list = compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)
        lt = compute_look_through(
            ledger,
            pan=pan or None,
            bucket=bucket,
            holdings_list=holdings_list,
            staleness_days=staleness,
            replay=rep,
        )
        return LookThroughResponse(
            **lookthrough_payload(lt, pan_id=_pan_id_for(ledger, pan or None))
        )

    return ledger_cache.derived(ledger, key, build, key_check=key_check)
