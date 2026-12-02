from typing import cast

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import roles as svc
from ferryman.api.deps import get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import PermissionOut, RoleCreate, RoleOut, RoleUpdate
from ferryman.db.models.user import User

router = APIRouter()


@router.get("/roles", response_model=list[RoleOut])
def list_roles(actor: Principal = Depends(require("roles:view")), db: Session = Depends(get_session)):
    return svc.list_roles(db, actor.tenant_id)


@router.get("/roles/permissions", response_model=list[PermissionOut])
def permission_catalog(actor: Principal = Depends(require("roles:view"))):
    return svc.permission_catalog()


@router.post("/roles", response_model=RoleOut, status_code=201)
def create_role(
    body: RoleCreate, actor: Principal = Depends(require("roles:create")), db: Session = Depends(get_session)
):
    out = svc.create_role(db, cast(User, actor.user), body)
    audit.record(db, actor, "role.create", "role", out["id"], out["name"], {"permissions": out["permissions"]})
    return out


@router.patch("/roles/{role_id}", response_model=RoleOut)
def update_role(
    role_id: str,
    body: RoleUpdate,
    actor: Principal = Depends(require("roles:update")),
    db: Session = Depends(get_session),
):
    out = svc.update_role(db, cast(User, actor.user), role_id, body)
    audit.record(db, actor, "role.update", "role", out["id"], out["name"], audit.changed_fields(body))
    return out


@router.delete("/roles/{role_id}", status_code=204)
def delete_role(role_id: str, actor: Principal = Depends(require("roles:delete")), db: Session = Depends(get_session)):
    before = svc.get_role(db, actor.tenant_id, role_id)
    svc.delete_role(db, cast(User, actor.user), role_id)
    audit.record(db, actor, "role.delete", "role", role_id, before.name)
    return Response(status_code=204)
