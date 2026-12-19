"""Health endpoint."""

from __future__ import annotations

import logging

from fastapi import (
    APIRouter,
)

from chavanni.web.schemas import (
    HealthResponse,
)

log = logging.getLogger(__name__)


router = APIRouter()


@router.get("/api/health", response_model=HealthResponse, tags=["health"])
def health() -> HealthResponse:
    return HealthResponse(status="ok")
