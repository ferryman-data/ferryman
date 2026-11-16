import uuid

from fastapi import APIRouter, Depends, Response

from ferryman.api import audit
from ferryman.api import cloud_credentials as svc
from ferryman.api.deps import get_fernet, get_session, require
from ferryman.api.schemas import (
    AccessRoleOut,
    CloudCredentialCreate,
    CloudCredentialOut,
    CloudCredentialTestOut,
    CloudCredentialUpdate,
)

router = APIRouter()


@router.get("/cloud-credentials", response_model=list[CloudCredentialOut])
def list_credentials(actor=Depends(require("cloud_credentials:view")), db=Depends(get_session)):
    return svc.list_credentials(db, actor.tenant_id)


# Before /cloud-credentials/{credential_id}, which would read "access-roles" as an id.
@router.get("/cloud-credentials/access-roles", response_model=list[AccessRoleOut])
def access_roles(actor=Depends(require("cloud_credentials:view")), db=Depends(get_session)):
    return svc.access_role_options(db, actor.tenant_id)


@router.get("/cloud-credentials/{credential_id}", response_model=CloudCredentialOut)
def get_credential(credential_id: uuid.UUID, actor=Depends(require("cloud_credentials:view")), db=Depends(get_session)):
    return svc.get_credential(db, actor.tenant_id, credential_id)


@router.post("/cloud-credentials", response_model=CloudCredentialOut, status_code=201)
def create_credential(
    body: CloudCredentialCreate,
    actor=Depends(require("cloud_credentials:create")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    out = CloudCredentialOut.model_validate(svc.create_credential(db, fernet, actor.tenant_id, body))
    audit.record(db, actor, "cloud_credential.create", "cloud_credential", out.id, out.name, {"provider": out.provider})
    return out


@router.patch("/cloud-credentials/{credential_id}", response_model=CloudCredentialOut)
def update_credential(
    credential_id: uuid.UUID,
    body: CloudCredentialUpdate,
    actor=Depends(require("cloud_credentials:update")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    out = CloudCredentialOut.model_validate(svc.update_credential(db, fernet, actor.tenant_id, credential_id, body))
    audit.record(db, actor, "cloud_credential.update", "cloud_credential", out.id, out.name, audit.changed_fields(body))
    return out


@router.delete("/cloud-credentials/{credential_id}", status_code=204)
def delete_credential(
    credential_id: uuid.UUID, actor=Depends(require("cloud_credentials:delete")), db=Depends(get_session)
):
    name = svc.delete_credential(db, actor.tenant_id, credential_id)
    audit.record(db, actor, "cloud_credential.delete", "cloud_credential", credential_id, name)
    return Response(status_code=204)


@router.post("/cloud-credentials/{credential_id}/test", response_model=CloudCredentialTestOut)
def test_credential(
    credential_id: uuid.UUID,
    actor=Depends(require("cloud_credentials:update")),
    db=Depends(get_session),
    fernet=Depends(get_fernet),
):
    return svc.test_credential(db, fernet, actor.tenant_id, credential_id)
