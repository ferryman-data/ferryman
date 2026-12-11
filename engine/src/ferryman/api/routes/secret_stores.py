import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import secret_stores as svc
from ferryman.api.deps import get_fernet, get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import (
    AccessTeamOut,
    ConnectionCredentialOut,
    SecretStoreCreate,
    SecretStoreOut,
    SecretStoreTest,
    SecretStoreTestOut,
    SecretStoreUpdate,
)
from ferryman.secrets import Keys

router = APIRouter()


@router.get("/secret-stores", response_model=list[SecretStoreOut])
def list_stores(actor: Principal = Depends(require("secret_stores:view")), db: Session = Depends(get_session)):
    return svc.list_stores(db, actor.tenant_id)


# Before /secret-stores/{store_id}, which would read "access-teams" as an id.
@router.get("/secret-stores/access-teams", response_model=list[AccessTeamOut])
def access_teams(actor: Principal = Depends(require("secret_stores:view")), db: Session = Depends(get_session)):
    return svc.access_team_options(db, actor.tenant_id)


# The cloud credentials the caller may have a store sign in with: its cloud's, and only those the
# caller may give out, as a connection's are. Before /secret-stores/{store_id} too.
@router.get("/secret-stores/cloud-credentials", response_model=list[ConnectionCredentialOut])
def usable_cloud_credentials(
    actor: Principal = Depends(require("secret_stores:view")), db: Session = Depends(get_session)
):
    return svc.usable_credentials(db, actor)


@router.get("/secret-stores/{store_id}", response_model=SecretStoreOut)
def get_store(
    store_id: uuid.UUID,
    actor: Principal = Depends(require("secret_stores:view")),
    db: Session = Depends(get_session),
):
    return svc.get_store(db, actor.tenant_id, store_id)


@router.post("/secret-stores", response_model=SecretStoreOut, status_code=201)
def create_store(
    body: SecretStoreCreate,
    actor: Principal = Depends(require("secret_stores:create")),
    db: Session = Depends(get_session),
):
    out = svc.create_store(db, actor, body)
    audit.record(db, actor, "secret_store.create", "secret_store", out["id"], out["name"], {"type": out["type"]})
    return out


@router.patch("/secret-stores/{store_id}", response_model=SecretStoreOut)
def update_store(
    store_id: uuid.UUID,
    body: SecretStoreUpdate,
    actor: Principal = Depends(require("secret_stores:update")),
    db: Session = Depends(get_session),
):
    out = svc.update_store(db, actor, store_id, body)
    audit.record(db, actor, "secret_store.update", "secret_store", out["id"], out["name"], audit.changed_fields(body))
    return out


@router.delete("/secret-stores/{store_id}", status_code=204)
def delete_store(
    store_id: uuid.UUID,
    actor: Principal = Depends(require("secret_stores:delete")),
    db: Session = Depends(get_session),
):
    name = svc.delete_store(db, actor.tenant_id, store_id)
    audit.record(db, actor, "secret_store.delete", "secret_store", store_id, name)
    return Response(status_code=204)


@router.post("/secret-stores/{store_id}/test", response_model=SecretStoreTestOut)
def test_store(
    store_id: uuid.UUID,
    body: SecretStoreTest,
    actor: Principal = Depends(require("secret_stores:update")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    return svc.test_store(db, fernet, actor.tenant_id, store_id, body)
