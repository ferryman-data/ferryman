import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import connection_access as access
from ferryman.api import pipelines as svc
from ferryman.api.deps import get_fernet, get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import (
    DataLossAcknowledgement,
    FilterText,
    PipelineCreate,
    PipelineOut,
    PipelineUpdate,
    PipelineValidateRequest,
    ValidationOut,
)
from ferryman.enums import PipelineStatus
from ferryman.secrets import Keys

router = APIRouter()


@router.post("/pipelines", response_model=PipelineOut, status_code=201)
def create(
    body: PipelineCreate,
    actor: Principal = Depends(require("connections:use", "pipelines:create")),
    db: Session = Depends(get_session),
):
    svc.lock_connections(db, [body.source_connection_id, body.destination_connection_id])
    access.require_use(db, actor, body.source_connection_id, referenced=True)
    access.require_use(db, actor, body.destination_connection_id, referenced=True)
    svc.require_key_override(actor, body.accept_unverified_key)
    out = svc.create_pipeline(db, actor.tenant_id, body, actor.name)
    # The losses accepted with it, by column and kind: names, never values.
    accepted = _losses_named(out["data_loss_acknowledged"])
    detail = {**({"data_loss": accepted} if accepted else {}), **_key_named(out)}
    audit.record(db, actor, "pipeline.create", "pipeline", out["id"], out["name"], detail or None)
    return out


def _key_named(out: dict) -> dict:
    # A key accepted unproved (#580), by its kind and columns: the event says who and when.
    key = out["unverified_key"]
    return {"unverified_key": {"kind": key["kind"], "columns": key["columns"]}} if key else {}


def _losses_named(losses) -> list[dict]:
    return [{"column": loss["column"], "kind": loss["kind"], "key": loss["key"]} for loss in losses]


@router.post("/pipelines/validate", response_model=ValidationOut)
def validate(
    body: PipelineValidateRequest,
    actor: Principal = Depends(require("connections:use", "pipelines:create")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, body.source_connection_id, referenced=True)
    access.require_use(db, actor, body.destination_connection_id, referenced=True)
    svc.require_key_override_at_pre_flight(db, actor, body)
    return svc.validate_pipeline(db, fernet, actor.tenant_id, body, actor.name)


@router.get("/pipelines", response_model=list[PipelineOut])
def list_pipelines(
    status: PipelineStatus | None = None,
    name: Annotated[str | None, Query(max_length=255), FilterText] = None,
    actor: Principal = Depends(require("pipelines:view")),
    db: Session = Depends(get_session),
):
    # Filters for a caller that wants part of the list (#273). The answer stays a bare array,
    # whole: a deployment's pipelines are a bounded list.
    return _with_usable(db, actor, svc.list_pipelines(db, actor.tenant_id, status, name))


def _with_usable(db: Session, actor: Principal, pipelines: list[dict]) -> list[dict]:
    # Whether the caller may change or run each one (connection_access.require_pipeline_use), so
    # a page offers only what the API will do.
    ids = {uuid.UUID(p[side]) for p in pipelines for side in ("source_connection_id", "destination_connection_id")}
    usable = access.usable_connections(db, actor, ids)
    return [
        {
            **p,
            "usable": usable.get(p["source_connection_id"], True) and usable.get(p["destination_connection_id"], True),
        }
        for p in pipelines
    ]


@router.get("/pipelines/{pipeline_id}", response_model=PipelineOut)
def get_pipeline(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("pipelines:view")), db: Session = Depends(get_session)
):
    return _with_usable(db, actor, [svc.get_pipeline(db, actor.tenant_id, pipeline_id)])[0]


@router.patch("/pipelines/{pipeline_id}", response_model=PipelineOut)
def update_pipeline(
    pipeline_id: uuid.UUID,
    body: PipelineUpdate,
    actor: Principal = Depends(require("pipelines:update")),
    db: Session = Depends(get_session),
):
    access.require_pipeline_use(db, actor, pipeline_id)
    before = svc.stored_acceptance(db, actor, pipeline_id)
    out = svc.update_pipeline(db, actor, pipeline_id, body)
    # Only an acceptance this edit gave: the stored one sent back is still whoever gave it's.
    given = out["unverified_key"] is not None and out["unverified_key"] != before
    detail = {**audit.changed_fields(body), **(_key_named(out) if given else {})}
    audit.record(db, actor, "pipeline.update", "pipeline", out["id"], out["name"], detail)
    return out


@router.post("/pipelines/{pipeline_id}/data-loss/acknowledge", response_model=PipelineOut)
def acknowledge_data_loss(
    pipeline_id: uuid.UUID,
    body: DataLossAcknowledgement,
    actor: Principal = Depends(require("pipelines:update")),
    db: Session = Depends(get_session),
):
    losses = [loss.model_dump(by_alias=True, mode="json") for loss in body.losses]
    access.require_pipeline_use(db, actor, pipeline_id)
    out = svc.acknowledge_data_loss(db, actor, pipeline_id, losses)
    audit.record(
        db,
        actor,
        "pipeline.acknowledge_data_loss",
        "pipeline",
        out["id"],
        out["name"],
        {"data_loss": _losses_named(losses)},
    )
    return out


@router.post("/pipelines/{pipeline_id}/pause", response_model=PipelineOut)
def pause_pipeline(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("pipelines:operate")), db: Session = Depends(get_session)
):
    access.require_pipeline_use(db, actor, pipeline_id)
    out = svc.set_status(db, actor.tenant_id, pipeline_id, "pause")
    audit.record(db, actor, "pipeline.pause", "pipeline", out["id"], out["name"])
    return out


@router.post("/pipelines/{pipeline_id}/resume", response_model=PipelineOut)
def resume_pipeline(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("pipelines:operate")), db: Session = Depends(get_session)
):
    access.require_pipeline_use(db, actor, pipeline_id)
    out = svc.set_status(db, actor.tenant_id, pipeline_id, "resume")
    audit.record(db, actor, "pipeline.resume", "pipeline", out["id"], out["name"])
    return out


@router.post("/pipelines/{pipeline_id}/disable", response_model=PipelineOut)
def disable_pipeline(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("pipelines:operate")), db: Session = Depends(get_session)
):
    access.require_pipeline_use(db, actor, pipeline_id)
    out = svc.set_status(db, actor.tenant_id, pipeline_id, "disable")
    audit.record(db, actor, "pipeline.disable", "pipeline", out["id"], out["name"])
    return out


@router.post("/pipelines/{pipeline_id}/enable", response_model=PipelineOut)
def enable_pipeline(
    pipeline_id: uuid.UUID, actor: Principal = Depends(require("pipelines:operate")), db: Session = Depends(get_session)
):
    access.require_pipeline_use(db, actor, pipeline_id)
    out = svc.set_status(db, actor.tenant_id, pipeline_id, "enable")
    audit.record(db, actor, "pipeline.enable", "pipeline", out["id"], out["name"])
    return out


@router.delete("/pipelines/{pipeline_id}")
def delete_pipeline(
    pipeline_id: uuid.UUID,
    drop_destination_table: bool = False,
    actor: Principal = Depends(require("pipelines:delete")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    before = svc.get_pipeline(db, actor.tenant_id, pipeline_id)
    access.require_pipeline_use(db, actor, pipeline_id)
    warnings = svc.delete_pipeline(db, fernet, actor.tenant_id, pipeline_id, drop_destination_table)
    audit.record(
        db,
        actor,
        "pipeline.delete",
        "pipeline",
        pipeline_id,
        before["name"],
        {"drop_destination_table": drop_destination_table},
    )
    if warnings:
        return JSONResponse({"warnings": warnings}, status_code=200)
    return Response(status_code=204)
