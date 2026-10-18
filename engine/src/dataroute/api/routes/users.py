import uuid

from fastapi import APIRouter, Depends, Response

from dataroute.api import audit, users as svc
from dataroute.api.deps import get_session, require
from dataroute.api.schemas import UserCreate, UserOut, UserUpdate

router = APIRouter()


@router.get("/users", response_model=list[UserOut])
def list_users(admin=Depends(require("users:view")), db=Depends(get_session)):
    return svc.list_users(db, admin.tenant_id)


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, admin=Depends(require("users:manage")), db=Depends(get_session)):
    out = svc.create_user(db, admin.tenant_id, body)
    audit.record(db, admin, "user.create", "user", out["id"], out["email"], {"role": out["role"]})
    return out


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    admin=Depends(require("users:manage")),
    db=Depends(get_session),
):
    out = svc.update_user(db, admin.tenant_id, user_id, admin, body)
    audit.record(
        db, admin, "user.update", "user", out["id"], out["email"], audit.changed_fields(body)
    )
    return out


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: uuid.UUID, admin=Depends(require("users:manage")), db=Depends(get_session)):
    before = svc.get_user(db, admin.tenant_id, user_id)
    svc.delete_user(db, admin.tenant_id, user_id, admin)
    audit.record(db, admin, "user.delete", "user", user_id, before["email"])
    return Response(status_code=204)
