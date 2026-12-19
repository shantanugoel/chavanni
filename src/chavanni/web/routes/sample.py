"""Sample-data switch routes (issue #36)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from chavanni.core.data_mode import DataModeController, DataModeError, sample_config
from chavanni.web.auth import require_full_session
from chavanni.web.routes.common import (
    RealDbDep,
    get_real_config,
)
from chavanni.web.schemas import DataModeResponse

router = APIRouter()


def _response(controller: DataModeController) -> DataModeResponse:
    mode = controller.current_mode()
    return DataModeResponse(
        data_mode=mode,
        sample_database_path=(
            str(sample_config(controller.real_config).db_path) if mode == "sample" else None
        ),
    )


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
