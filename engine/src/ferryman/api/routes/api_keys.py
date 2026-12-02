import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ferryman.api import api_keys as svc
from ferryman.api import audit
from ferryman.api.deps import get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    ApiKeyRotate,
    ApiKeyUpdate,
    PermissionOut,
)

router = APIRouter()


@router.get("/api-keys", response_model=list[ApiKeyOut])
def list_keys(actor: Principal = Depends(require("api_keys:view")), db: Session = Depends(get_session)):
    return svc.list_keys(db, actor.tenant_id)


@router.get("/api-keys/permissions", response_model=list[PermissionOut])
def grantable_permissions(actor: Principal = Depends(require("api_keys:view"))):
    return svc.grantable_permissions()


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=201)
def create_key(
    body: ApiKeyCreate, actor: Principal = Depends(require("api_keys:create")), db: Session = Depends(get_session)
):
    out = svc.create_key(db, actor, body)
    audit.record(
        db,
        actor,
        "api_key.create",
        "api_key",
        out["id"],
        out["name"],
        {"permissions": out["permissions"], "expires_at": out["expires_at"].isoformat()},
    )
    return out


@router.post("/api-keys/{key_id}/rotate", response_model=ApiKeyCreated)
def rotate_key(
    key_id: uuid.UUID,
    body: ApiKeyRotate,
    actor: Principal = Depends(require("api_keys:create")),
    db: Session = Depends(get_session),
):
    out = svc.rotate_key(db, actor, key_id, body)
    audit.record(
        db,
        actor,
        "api_key.rotate",
        "api_key",
        key_id,
        out["name"],
        {"expires_at": out["expires_at"].isoformat()},
    )
    return out


@router.patch("/api-keys/{key_id}", response_model=ApiKeyOut)
def update_key(
    key_id: uuid.UUID,
    body: ApiKeyUpdate,
    actor: Principal = Depends(require("api_keys:create")),
    db: Session = Depends(get_session),
):
    out = svc.update_key(db, actor, key_id, body)
    audit.record(db, actor, "api_key.update", "api_key", key_id, out["name"], audit.changed_fields(body))
    return out


@router.delete("/api-keys/{key_id}", status_code=204)
def revoke_key(
    key_id: uuid.UUID, actor: Principal = Depends(require("api_keys:revoke")), db: Session = Depends(get_session)
):
    name = svc.revoke_key(db, actor.tenant_id, key_id)
    audit.record(db, actor, "api_key.revoke", "api_key", key_id, name)
    return Response(status_code=204)
