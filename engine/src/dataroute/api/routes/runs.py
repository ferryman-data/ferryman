import uuid

from fastapi import APIRouter, Depends

from dataroute.api import runs as svc
from dataroute.api.deps import current_user, get_session
from dataroute.api.schemas import RunOut, RunPage

router = APIRouter()


@router.get("/runs", response_model=RunPage)
def list_runs(
    pipeline_id: uuid.UUID | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    user=Depends(current_user),
    db=Depends(get_session),
):
    return svc.list_runs(db, user.tenant_id, pipeline_id, status, limit, offset)


@router.get("/pipelines/{pipeline_id}/runs", response_model=RunPage)
def list_pipeline_runs(
    pipeline_id: uuid.UUID,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    user=Depends(current_user),
    db=Depends(get_session),
):
    return svc.list_pipeline_runs(db, user.tenant_id, pipeline_id, status, limit, offset)


@router.post("/pipelines/{pipeline_id}/runs", response_model=RunOut, status_code=201)
def trigger_run(pipeline_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    return svc.trigger_run(db, user.tenant_id, pipeline_id)


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    return svc.get_run(db, user.tenant_id, run_id)
