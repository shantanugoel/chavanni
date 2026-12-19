"""Background job routes."""

from __future__ import annotations

import logging

from fastapi import (
    APIRouter,
    HTTPException,
    Request,
)

from chavanni.core.jobs import JOBS, run_job
from chavanni.web.auth import (
    require_full_session,
)
from chavanni.web.routes.common import (
    DbDep,
    get_config,
)
from chavanni.web.schemas import (
    JobRunDto,
)

log = logging.getLogger(__name__)


router = APIRouter()


@router.get("/api/jobs", response_model=list[JobRunDto], tags=["jobs"])
def list_jobs(request: Request, conn: DbDep) -> list[JobRunDto]:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    rows = conn.execute("SELECT * FROM job_runs ORDER BY id DESC LIMIT 40").fetchall()
    return [
        JobRunDto(
            id=r["id"],
            job_name=r["job_name"],
            status=r["status"],
            started_at=r["started_at"],
            finished_at=r["finished_at"],
            summary=r["summary"] or "{}",
            error=r["error"],
        )
        for r in rows
    ]


@router.post("/api/jobs/{job_name}/run", tags=["jobs"])
def trigger_job(job_name: str, request: Request, conn: DbDep) -> dict:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    if job_name not in JOBS:
        raise HTTPException(status_code=404, detail=f"Unknown job '{job_name}'.")
    if cfg.sample_mode and job_name != "backup":
        raise HTTPException(
            status_code=400,
            detail="Feeds and sync jobs do not run for sample data. Sample mode makes no network requests.",
        )
    try:
        res = run_job(cfg, job_name)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"job_name": res.job_name, "status": res.status, "summary": res.summary}
