import uuid

from fastapi import APIRouter, Depends, Response

from dataroute.api import users as svc
from dataroute.api.deps import get_session, require_admin
from dataroute.api.schemas import UserCreate, UserOut, UserUpdate

router = APIRouter()


@router.get("/users", response_model=list[UserOut])
def list_users(admin=Depends(require_admin), db=Depends(get_session)):
    return svc.list_users(db, admin.tenant_id)


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, admin=Depends(require_admin), db=Depends(get_session)):
    return svc.create_user(db, admin.tenant_id, body)


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    admin=Depends(require_admin),
    db=Depends(get_session),
):
    return svc.update_user(db, admin.tenant_id, user_id, admin, body)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: uuid.UUID, admin=Depends(require_admin), db=Depends(get_session)):
    svc.delete_user(db, admin.tenant_id, user_id, admin)
    return Response(status_code=204)
