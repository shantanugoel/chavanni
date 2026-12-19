"""Ledger export routes."""

from __future__ import annotations

import logging

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.responses import PlainTextResponse

from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.ledger_export import export_ledger_csv as build_ledger_csv
from chavanni.web.auth import (
    require_full_session,
)
from chavanni.web.presenters import (
    _scope_pan,
)
from chavanni.web.routes.common import (
    DbDep,
    get_config,
)

log = logging.getLogger(__name__)


router = APIRouter()


@router.get("/api/export/ledger.csv", tags=["portfolio"])
def export_ledger_csv(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
) -> PlainTextResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    filename = "chavanni_sample_ledger.csv" if cfg.sample_mode else "chavanni_ledger.csv"
    return PlainTextResponse(
        content=build_ledger_csv(conn, pan),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/api/export/ledger.zip", tags=["portfolio"])
def export_ledger_zip(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
) -> Response:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    if pan_id is not None:
        raise HTTPException(
            status_code=400,
            detail="A complete ledger archive covers the whole household; clear the person filter to export it.",
        )
    filename = "chavanni_sample_ledger.zip" if cfg.sample_mode else "chavanni_ledger.zip"
    return Response(
        content=export_ledger_archive(conn),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
