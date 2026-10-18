import uuid

from fastapi import APIRouter, Depends, Response

from dataroute.api import audit, users as svc
from dataroute.api.deps import get_session, require
from dataroute.api.schemas import PasswordReset, RoleChange, UserCreate, UserOut

router = APIRouter()


@router.get("/users", response_model=list[UserOut])
def list_users(admin=Depends(require("users:view")), db=Depends(get_session)):
    return svc.list_users(db, admin.tenant_id)


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, admin=Depends(require("users:create")), db=Depends(get_session)):
    out = svc.create_user(db, admin, body)
    audit.record(db, admin, "user.create", "user", out["id"], out["email"], {"role": out["role_name"]})
    return out


@router.patch("/users/{user_id}", response_model=UserOut)
def reset_password(
    user_id: uuid.UUID,
    body: PasswordReset,
    admin=Depends(require("users:update")),
    db=Depends(get_session),
):
    out = svc.reset_password(db, admin, user_id, body)
    audit.record(db, admin, "user.update", "user", out["id"], out["email"], audit.changed_fields(body))
    return out


@router.put("/users/{user_id}/role", response_model=UserOut)
def set_role(
    user_id: uuid.UUID,
    body: RoleChange,
    admin=Depends(require("users:set_role")),
    db=Depends(get_session),
):
    out = svc.set_role(db, admin, user_id, body)
    audit.record(db, admin, "user.set_role", "user", out["id"], out["email"], {"role": out["role_name"]})
    return out


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: uuid.UUID, admin=Depends(require("users:delete")), db=Depends(get_session)):
    before = svc.get_user(db, admin.tenant_id, user_id)
    svc.delete_user(db, admin.tenant_id, user_id, admin)
    audit.record(db, admin, "user.delete", "user", user_id, before["email"])
    return Response(status_code=204)
