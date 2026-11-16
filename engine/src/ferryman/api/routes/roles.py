from fastapi import APIRouter, Depends, Response

from ferryman.api import audit
from ferryman.api import roles as svc
from ferryman.api.deps import get_session, require
from ferryman.api.schemas import PermissionOut, RoleCreate, RoleOut, RoleUpdate

router = APIRouter()


@router.get("/roles", response_model=list[RoleOut])
def list_roles(actor=Depends(require("roles:view")), db=Depends(get_session)):
    return svc.list_roles(db, actor.tenant_id)


@router.get("/roles/permissions", response_model=list[PermissionOut])
def permission_catalog(actor=Depends(require("roles:view"))):
    return svc.permission_catalog()


@router.post("/roles", response_model=RoleOut, status_code=201)
def create_role(body: RoleCreate, actor=Depends(require("roles:create")), db=Depends(get_session)):
    out, _ = svc.create_role(db, actor.user, body)
    audit.record(db, actor, "role.create", "role", out["id"], out["name"], {"permissions": out["permissions"]})
    return out


@router.patch("/roles/{role_id}", response_model=RoleOut)
def update_role(role_id: str, body: RoleUpdate, actor=Depends(require("roles:update")), db=Depends(get_session)):
    out = svc.update_role(db, actor.user, role_id, body)
    audit.record(db, actor, "role.update", "role", out["id"], out["name"], audit.changed_fields(body))
    return out


@router.delete("/roles/{role_id}", status_code=204)
def delete_role(role_id: str, actor=Depends(require("roles:delete")), db=Depends(get_session)):
    before = svc.get_role(db, actor.tenant_id, role_id)
    svc.delete_role(db, actor.user, role_id)
    audit.record(db, actor, "role.delete", "role", role_id, before.name)
    return Response(status_code=204)
