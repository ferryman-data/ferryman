import uuid

from fastapi import APIRouter, Depends, Response

from dataroute.api import connections as svc
from dataroute.api.deps import current_user, get_fernet, get_session
from dataroute.api.schemas import ConnectionCreate, ConnectionOut, ConnectionUpdate

router = APIRouter()


@router.post("/connections", response_model=ConnectionOut, status_code=201)
def create(
    body: ConnectionCreate,
    user=Depends(current_user),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    return svc.create_connection(db, fernet, user.tenant_id, body)


@router.get("/connections", response_model=list[ConnectionOut])
def list_connections(user=Depends(current_user), db=Depends(get_session)):
    return svc.list_connections(db, user.tenant_id)


@router.get("/connections/{conn_id}", response_model=ConnectionOut)
def get_connection(conn_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    return svc.get_connection(db, user.tenant_id, conn_id)


@router.patch("/connections/{conn_id}", response_model=ConnectionOut)
def update_connection(
    conn_id: uuid.UUID,
    body: ConnectionUpdate,
    user=Depends(current_user),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    return svc.update_connection(db, fernet, user.tenant_id, conn_id, body)


@router.delete("/connections/{conn_id}", status_code=204)
def delete_connection(conn_id: uuid.UUID, user=Depends(current_user), db=Depends(get_session)):
    svc.delete_connection(db, user.tenant_id, conn_id)
    return Response(status_code=204)


@router.post("/connections/{conn_id}/test")
def test_connection(
    conn_id: uuid.UUID,
    user=Depends(current_user),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
) -> dict:
    return svc.test_connection(db, fernet, user.tenant_id, conn_id)


@router.get("/connections/{conn_id}/streams")
def streams(
    conn_id: uuid.UUID,
    user=Depends(current_user),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
) -> dict:
    return {"streams": svc.list_streams_for(db, fernet, user.tenant_id, conn_id)}


@router.get("/connections/{conn_id}/streams/{stream}/schema")
def stream_schema(
    conn_id: uuid.UUID,
    stream: str,
    user=Depends(current_user),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
) -> dict:
    return svc.get_stream_schema(db, fernet, user.tenant_id, conn_id, stream)
