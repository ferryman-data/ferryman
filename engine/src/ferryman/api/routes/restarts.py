import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import connection_access as access
from ferryman.api import restarts as svc
from ferryman.api.deps import get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import PipelineOut, RestartPointOut, RestartRequest

router = APIRouter()


@router.get("/pipelines/{pipeline_id}/restart-points", response_model=list[RestartPointOut])
def restart_points(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("pipelines:update")), db: Session = Depends(get_session)
):
    return svc.restart_points(db, actor.tenant_id, pipeline_id)


@router.put("/pipelines/{pipeline_id}/restart", response_model=PipelineOut)
def set_restart(
    pipeline_id: uuid.UUID,
    body: RestartRequest,
    actor: Principal = Depends(require("pipelines:update")),
    db: Session = Depends(get_session),
):
    access.require_pipeline_use(db, actor, pipeline_id)
    out = svc.set_restart(db, actor.tenant_id, pipeline_id, body)
    # Which run, never its watermark: a cursor value is the source's data.
    detail = {"from": body.from_, **({"run_id": str(body.run_id)} if body.from_ == "run" else {})}
    audit.record(db, actor, "pipeline.restart", "pipeline", out["id"], out["name"], detail)
    return out


@router.delete("/pipelines/{pipeline_id}/restart", response_model=PipelineOut)
def cancel_restart(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("pipelines:update")), db: Session = Depends(get_session)
):
    access.require_pipeline_use(db, actor, pipeline_id)
    out = svc.cancel_restart(db, actor.tenant_id, pipeline_id)
    audit.record(db, actor, "pipeline.restart_cancel", "pipeline", out["id"], out["name"])
    return out
