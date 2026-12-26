"""Sample-data switch routes (issue #36)."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, HTTPException, Request

from chavanni.core.data_mode import DataModeController, DataModeError, sample_config
from chavanni.web.auth import require_full_session
from chavanni.web.routes.common import (
    RealDbDep,
    get_real_config,
)
from chavanni.web.routes.spa import page_build
from chavanni.web.schemas import DataModeResponse

router = APIRouter()


def _ledger_version(ctx) -> str:
    try:
        return ctx.ledger_cache.version()
    except (OSError, sqlite3.Error):
        # A missing/damaged sample database must not make the lightweight mode poll fail.
        return ""


def _poll_status(ctx) -> tuple[int, str, int, int, str, str]:
    pending_count, queue_ver = 0, ""
    active_alerts, other_alerts, alerts_ver = 0, 0, ""
    plugins_ver = ""
    try:
        from chavanni.core.alerts import alerts_status
        from chavanni.core.db.connect import connect_ro
        from chavanni.core.extensions.plugins import plugins_version
        from chavanni.core.review_queue import queue_status

        conn = connect_ro(ctx.config.db_path)
    except (OSError, sqlite3.Error):  # without versions the page keeps its last counts
        return pending_count, queue_ver, active_alerts, other_alerts, alerts_ver, plugins_ver
    try:
        try:
            pending_count, queue_ver = queue_status(conn)
        except (OSError, sqlite3.Error):  # as above
            pass
        try:
            active_alerts, other_alerts, alerts_ver = alerts_status(conn)
        except (OSError, sqlite3.Error):  # as above
            pass
        try:
            plugins_ver = plugins_version(conn)
        except (OSError, sqlite3.Error):  # as above
            pass
    finally:
        conn.close()
    return pending_count, queue_ver, active_alerts, other_alerts, alerts_ver, plugins_ver


def _response(controller: DataModeController) -> DataModeResponse:
    ctx = controller.pin()
    try:
        mode = ctx.mode
        (
            pending_count,
            queue_ver,
            active_alerts,
            other_alerts,
            alerts_ver,
            plugins_ver,
        ) = _poll_status(ctx)
        return DataModeResponse(
            data_mode=mode,
            sample_database_path=(
                str(sample_config(controller.real_config).db_path) if mode == "sample" else None
            ),
            ledger_version=_ledger_version(ctx),
            pending_review_count=pending_count,
            review_queue_version=queue_ver,
            active_alert_count=active_alerts,
            other_alert_count=other_alerts,
            alerts_version=alerts_ver,
            plugins_version=plugins_ver,
            page_build=page_build(),
        )
    finally:
        controller.unpin(ctx)


@router.get("/api/data-mode", response_model=DataModeResponse, tags=["sample"])
def get_data_mode(request: Request, conn: RealDbDep) -> DataModeResponse:
    cfg = get_real_config(request)
    # Read-only session check: polling this endpoint never writes to the real database.
    require_full_session(request, conn, cfg, touch=False)
    controller: DataModeController = request.app.state.data_mode
    return _response(controller)


@router.post("/api/sample-data/enter", response_model=DataModeResponse, tags=["sample"])
def enter_sample_data(request: Request, conn: RealDbDep) -> DataModeResponse:
    cfg = get_real_config(request)
    require_full_session(request, conn, cfg, touch=False)
    controller: DataModeController = request.app.state.data_mode
    try:
        controller.enter_sample()
    except DataModeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _response(controller)


@router.post("/api/sample-data/leave", response_model=DataModeResponse, tags=["sample"])
def leave_sample_data(request: Request, conn: RealDbDep) -> DataModeResponse:
    cfg = get_real_config(request)
    require_full_session(request, conn, cfg, touch=False)
    controller: DataModeController = request.app.state.data_mode
    try:
        controller.leave_sample()
    except DataModeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _response(controller)
