import uuid
from typing import cast

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import users as svc
from ferryman.api.deps import get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import PasswordReset, RoleChange, UserCreate, UserOut
from ferryman.db.models.user import User

router = APIRouter()


@router.get("/users", response_model=list[UserOut])
def list_users(actor: Principal = Depends(require("users:view")), db: Session = Depends(get_session)):
    return svc.list_users(db, actor.tenant_id)


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(
    body: UserCreate, actor: Principal = Depends(require("users:create")), db: Session = Depends(get_session)
):
    out = svc.create_user(db, cast(User, actor.user), body)
    audit.record(db, actor, "user.create", "user", out["id"], out["email"], {"role": out["role_name"]})
    return out


@router.patch("/users/{user_id}", response_model=UserOut)
def reset_password(
    user_id: uuid.UUID,
    body: PasswordReset,
    actor: Principal = Depends(require("users:update")),
    db: Session = Depends(get_session),
):
    out = svc.reset_password(db, cast(User, actor.user), user_id, body)
    audit.record(db, actor, "user.update", "user", out["id"], out["email"], audit.changed_fields(body))
    return out


@router.put("/users/{user_id}/role", response_model=UserOut)
def set_role(
    user_id: uuid.UUID,
    body: RoleChange,
    actor: Principal = Depends(require("users:set_role")),
    db: Session = Depends(get_session),
):
    out = svc.set_role(db, cast(User, actor.user), user_id, body)
    audit.record(db, actor, "user.set_role", "user", out["id"], out["email"], {"role": out["role_name"]})
    return out


@router.delete("/users/{user_id}", status_code=204)
def delete_user(
    user_id: uuid.UUID, actor: Principal = Depends(require("users:delete")), db: Session = Depends(get_session)
):
    before = svc.get_user(db, actor.tenant_id, user_id)
    svc.delete_user(db, actor.tenant_id, user_id, cast(User, actor.user))
    audit.record(db, actor, "user.delete", "user", user_id, before["email"])
    return Response(status_code=204)
