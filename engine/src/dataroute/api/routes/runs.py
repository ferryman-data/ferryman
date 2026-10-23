import uuid

from fastapi import APIRouter, Depends

from dataroute.api import audit, runs as svc
from dataroute.api.deps import get_session, require
from dataroute.api.schemas import RunStatsOut, RunOut, RunPage

router = APIRouter()


@router.get("/runs", response_model=RunPage)
def list_runs(
    pipeline_id: uuid.UUID | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    user=Depends(require("runs:view")),
    db=Depends(get_session),
):
    return svc.list_runs(db, user.tenant_id, pipeline_id, status, limit, offset)


@router.get("/runs/stats", response_model=RunStatsOut)
def run_stats(user=Depends(require("runs:view")), db=Depends(get_session)):
    return svc.run_stats(db, user.tenant_id)


@router.get("/pipelines/{pipeline_id}/runs", response_model=RunPage)
def list_pipeline_runs(
    pipeline_id: uuid.UUID,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    user=Depends(require("runs:view")),
    db=Depends(get_session),
):
    return svc.list_pipeline_runs(db, user.tenant_id, pipeline_id, status, limit, offset)


@router.get("/pipelines/{pipeline_id}/stats", response_model=RunStatsOut)
def pipeline_stats(pipeline_id: uuid.UUID, user=Depends(require("runs:view")), db=Depends(get_session)):
    return svc.pipeline_stats(db, user.tenant_id, pipeline_id)


@router.post("/pipelines/{pipeline_id}/runs", response_model=RunOut, status_code=201)
def trigger_run(pipeline_id: uuid.UUID, user=Depends(require("pipelines:operate")), db=Depends(get_session)):
    out = svc.trigger_run(db, user.tenant_id, pipeline_id)
    audit.record(db, user, "run.trigger", "run", out["id"], None, {"pipeline_id": str(pipeline_id)})
    return out



@router.post("/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: uuid.UUID, user=Depends(require("pipelines:operate")), db=Depends(get_session)):
    out = svc.cancel_run(db, user.tenant_id, run_id, user)
    audit.record(db, user, "run.cancel", "run", run_id, None, {"pipeline_id": str(out["pipeline_id"])})
    return out
