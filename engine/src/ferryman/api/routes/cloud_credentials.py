import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import cloud_credentials as svc
from ferryman.api.deps import get_fernet, get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import (
    AccessTeamOut,
    CloudCredentialCreate,
    CloudCredentialOut,
    CloudCredentialTestOut,
    CloudCredentialUpdate,
)
from ferryman.secrets import Keys

router = APIRouter()


@router.get("/cloud-credentials", response_model=list[CloudCredentialOut])
def list_credentials(actor: Principal = Depends(require("cloud_credentials:view")), db: Session = Depends(get_session)):
    return svc.list_credentials(db, actor.tenant_id)


# Before /cloud-credentials/{credential_id}, which would read "access-teams" as an id.
@router.get("/cloud-credentials/access-teams", response_model=list[AccessTeamOut])
def access_teams(actor: Principal = Depends(require("cloud_credentials:view")), db: Session = Depends(get_session)):
    return svc.access_team_options(db, actor.tenant_id)


@router.get("/cloud-credentials/{credential_id}", response_model=CloudCredentialOut)
def get_credential(
    credential_id: uuid.UUID,
    actor: Principal = Depends(require("cloud_credentials:view")),
    db: Session = Depends(get_session),
):
    return svc.get_credential(db, actor.tenant_id, credential_id)


@router.post("/cloud-credentials", response_model=CloudCredentialOut, status_code=201)
def create_credential(
    body: CloudCredentialCreate,
    actor: Principal = Depends(require("cloud_credentials:create")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    out = CloudCredentialOut.model_validate(svc.create_credential(db, fernet, actor.tenant_id, body))
    audit.record(db, actor, "cloud_credential.create", "cloud_credential", out.id, out.name, {"provider": out.provider})
    return out


@router.patch("/cloud-credentials/{credential_id}", response_model=CloudCredentialOut)
def update_credential(
    credential_id: uuid.UUID,
    body: CloudCredentialUpdate,
    actor: Principal = Depends(require("cloud_credentials:update")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    out = CloudCredentialOut.model_validate(svc.update_credential(db, fernet, actor.tenant_id, credential_id, body))
    audit.record(db, actor, "cloud_credential.update", "cloud_credential", out.id, out.name, audit.changed_fields(body))
    return out


@router.delete("/cloud-credentials/{credential_id}", status_code=204)
def delete_credential(
    credential_id: uuid.UUID,
    actor: Principal = Depends(require("cloud_credentials:delete")),
    db: Session = Depends(get_session),
):
    name = svc.delete_credential(db, actor.tenant_id, credential_id)
    audit.record(db, actor, "cloud_credential.delete", "cloud_credential", credential_id, name)
    return Response(status_code=204)


@router.post("/cloud-credentials/{credential_id}/test", response_model=CloudCredentialTestOut)
def test_credential(
    credential_id: uuid.UUID,
    actor: Principal = Depends(require("cloud_credentials:update")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    return svc.test_credential(db, fernet, actor.tenant_id, credential_id)
