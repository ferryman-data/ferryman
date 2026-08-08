import uuid

from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse

from dataroute.api import pipelines as svc
from dataroute.api.deps import current_user, get_fernet, get_session
from dataroute.api.schemas import (
    PipelineCreate,
    PipelineOut,
    PipelineUpdate,
    PipelineValidateRequest,
)
from dataroute.enums import PipelineStatus

router = APIRouter()


@router.post("/pipelines", response_model=PipelineOut, status_code=201)
def create(body: PipelineCreate, user=Depends(current_user), db=Depends(get_session)):
    return svc.create_pipeline(db, user.tenant_id, body)


@router.post("/pipelines/validate")
def validate(
    body: PipelineValidateRequest, user=Depends(current_user), db=Depends(get_session)
) -> dict:
    return svc.validate_pipeline(db, user.tenant_id, body)


@router.get("/pipelines", response_model=list[PipelineOut])
def list_pipelines(user=Depends(current_user), db=Depends(get_session)):
    return svc.list_pipelines(db, user.tenant_id)


@router.get("/pipelines/{pipeline_id}", response_model=PipelineOut)
def get_pipeline(pipeline_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    return svc.get_pipeline(db, user.tenant_id, pipeline_id)


@router.patch("/pipelines/{pipeline_id}", response_model=PipelineOut)
def update_pipeline(
    pipeline_id: uuid.UUID,
    body: PipelineUpdate,
    user=Depends(current_user),
    db=Depends(get_session),
):
    return svc.update_pipeline(db, user.tenant_id, pipeline_id, body)


@router.post("/pipelines/{pipeline_id}/pause", response_model=PipelineOut)
def pause_pipeline(pipeline_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    return svc.set_status(db, user.tenant_id, pipeline_id, PipelineStatus.PAUSED)


@router.post("/pipelines/{pipeline_id}/resume", response_model=PipelineOut)
def resume_pipeline(pipeline_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    return svc.set_status(db, user.tenant_id, pipeline_id, PipelineStatus.ACTIVE)


@router.post("/pipelines/{pipeline_id}/disable", response_model=PipelineOut)
def disable_pipeline(pipeline_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    return svc.set_status(db, user.tenant_id, pipeline_id, PipelineStatus.DISABLED)


@router.post("/pipelines/{pipeline_id}/enable", response_model=PipelineOut)
def enable_pipeline(pipeline_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    return svc.set_status(db, user.tenant_id, pipeline_id, PipelineStatus.ACTIVE)


@router.delete("/pipelines/{pipeline_id}")
def delete_pipeline(
    pipeline_id: uuid.UUID,
    drop_destination_table: bool = False,
    user=Depends(current_user),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    warnings = svc.delete_pipeline(
        db, fernet, user.tenant_id, pipeline_id, drop_destination_table
    )
    if warnings:
        return JSONResponse({"warnings": warnings}, status_code=200)
    return Response(status_code=204)
