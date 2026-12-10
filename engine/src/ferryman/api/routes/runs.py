import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import connection_access as access
from ferryman.api import runs as svc
from ferryman.api.deps import get_session, require
from ferryman.api.paging import DEFAULT_LIMIT
from ferryman.api.principal import Principal
from ferryman.api.schemas import RunCountsOut, RunOut, RunPage, RunStatsOut, SchemaChangePage
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import RunStatus

router = APIRouter()

_STATUSES = len(RunStatus)
# The most a floor on a run's rows or seconds may ask for: what a 32-bit integer holds.
_MAX_FLOOR = 2**31 - 1


def _names(actor: Principal) -> bool:
    # Whether a waiting run may name the connection it waits on: runs:view doesn't imply seeing
    # pipelines or the places they use (#138).
    return "pipelines:view" in actor.permissions


@router.get("/runs", response_model=RunPage)
def list_runs(
    pipeline_id: uuid.UUID | None = None,
    status: list[str] | None = Query(default=None, max_length=_STATUSES),
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    queued_after: datetime | None = None,
    queued_before: datetime | None = None,
    job_run_id: uuid.UUID | None = None,
    min_rows: int | None = Query(default=None, ge=0, le=_MAX_FLOOR),
    min_seconds: int | None = Query(default=None, ge=0, le=_MAX_FLOOR),
    actor: Principal = Depends(require("runs:view")),
    db: Session = Depends(get_session),
):
    return svc.list_runs(
        db,
        actor.tenant_id,
        pipeline_id,
        status,
        limit,
        offset,
        queued_after,
        queued_before,
        names=_names(actor),
        job_run_id=job_run_id,
        min_rows=min_rows,
        min_seconds=min_seconds,
    )


@router.get("/runs/stats", response_model=RunStatsOut)
def run_stats(actor: Principal = Depends(require("runs:view")), db: Session = Depends(get_session)):
    return svc.run_stats(db, actor.tenant_id)


@router.get("/runs/counts", response_model=RunCountsOut)
def run_counts(
    window: Literal["1h", "4h", "24h"] = "4h",
    actor: Principal = Depends(require("runs:view")),
    db: Session = Depends(get_session),
):
    return svc.run_counts(db, actor.tenant_id, window)


# After /runs/stats and /runs/counts, which it would otherwise take as an id.
@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, actor: Principal = Depends(require("runs:view")), db: Session = Depends(get_session)):
    return svc.get_run(db, actor.tenant_id, run_id, names=_names(actor))


@router.get("/pipelines/{pipeline_id}/runs", response_model=RunPage)
def list_pipeline_runs(
    pipeline_id: uuid.UUID,
    status: list[str] | None = Query(default=None, max_length=_STATUSES),
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    queued_after: datetime | None = None,
    queued_before: datetime | None = None,
    min_rows: int | None = Query(default=None, ge=0, le=_MAX_FLOOR),
    min_seconds: int | None = Query(default=None, ge=0, le=_MAX_FLOOR),
    actor: Principal = Depends(require("runs:view")),
    db: Session = Depends(get_session),
):
    return svc.list_pipeline_runs(
        db,
        actor.tenant_id,
        pipeline_id,
        status,
        limit,
        offset,
        queued_after,
        queued_before,
        names=_names(actor),
        min_rows=min_rows,
        min_seconds=min_seconds,
    )


@router.get("/pipelines/{pipeline_id}/schema-changes", response_model=SchemaChangePage)
def list_schema_changes(
    pipeline_id: uuid.UUID,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    actor: Principal = Depends(require("runs:view")),
    db: Session = Depends(get_session),
):
    return svc.list_schema_changes(db, actor.tenant_id, pipeline_id, limit, offset)


@router.get("/pipelines/{pipeline_id}/stats", response_model=RunStatsOut)
def pipeline_stats(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("runs:view")), db: Session = Depends(get_session)
):
    return svc.pipeline_stats(db, actor.tenant_id, pipeline_id)


@router.post("/pipelines/{pipeline_id}/runs", response_model=RunOut, status_code=201)
def trigger_run(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("pipelines:operate")), db: Session = Depends(get_session)
):
    access.require_pipeline_use(db, actor, pipeline_id)
    out = svc.trigger_run(db, actor.tenant_id, pipeline_id, names=_names(actor))
    name = audit.name_of(db, actor.tenant_id, "pipeline", pipeline_id)
    audit.record(db, actor, "run.trigger", "run", out["id"], name, {"pipeline_id": str(pipeline_id)})
    return out


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(
    run_id: uuid.UUID, actor: Principal = Depends(require("pipelines:operate")), db: Session = Depends(get_session)
):
    # An unknown run is the service's 404.
    run = db.get(PipelineRun, run_id)
    if run is not None and run.tenant_id == actor.tenant_id:
        access.require_pipeline_use(db, actor, run.pipeline_id)
    out = svc.cancel_run(db, actor.tenant_id, run_id, actor)
    name = audit.name_of(db, actor.tenant_id, "pipeline", uuid.UUID(str(out["pipeline_id"])))
    audit.record(db, actor, "run.cancel", "run", run_id, name, {"pipeline_id": str(out["pipeline_id"])})
    return out
