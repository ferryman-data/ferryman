import uuid
from typing import cast

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ferryman import cloud
from ferryman.api.connection_access import check_access_teams, in_a_team, team_options
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.principal import API_KEY, Principal
from ferryman.api.schemas import CloudCredentialCreate, CloudCredentialUpdate
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.connection import Connection
from ferryman.db.models.secret import Secret
from ferryman.db.models.secret_store import SecretStore
from ferryman.errors import CloudError
from ferryman.secrets import Keys


def _credential(db: Session, tenant_id: uuid.UUID, credential_id: uuid.UUID) -> CloudCredential:
    return get_in_tenant(db, CloudCredential, credential_id, tenant_id, "Cloud credential")


def _checked_settings(provider: str, settings: dict) -> dict:
    try:
        return cloud.check_settings(provider, settings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _store_secret(db: Session, fernet: Keys, tenant_id: uuid.UUID, name: str, value: str) -> Secret:
    secret = Secret(tenant_id=tenant_id, name=f"cloud:{name}", ciphertext=fernet.encrypt(value.encode()))
    db.add(secret)
    db.flush()
    return secret


def _unique_name(db: Session):
    # Round every write a taken name can be refused at: a flush meets the constraint before the
    # commit does.
    return conflict(db, "A cloud credential with that name already exists")


def can_attach(actor: Principal, access_teams: list | None) -> bool:
    # Whether the actor may give a connection this credential, or repoint one that has it. As a
    # connection's access_teams, except that a key may only use one open to everyone: cloud
    # credentials are never a key's to manage.
    if access_teams is None:
        return True
    if actor.kind == API_KEY:
        return False
    return in_a_team(actor, access_teams)


def usable_credentials(db: Session, actor: Principal) -> list[CloudCredential]:
    return [c for c in list_credentials(db, actor.tenant_id) if can_attach(actor, c.access_teams)]


def _connections_using(db: Session, credential_id: uuid.UUID) -> list[str]:
    return sorted(db.scalars(select(Connection.name).where(Connection.cloud_credential_id == credential_id)))


def list_credentials(db: Session, tenant_id: uuid.UUID) -> list[CloudCredential]:
    return list(
        db.scalars(select(CloudCredential).where(CloudCredential.tenant_id == tenant_id).order_by(CloudCredential.name))
    )


def get_credential(db: Session, tenant_id: uuid.UUID, credential_id: uuid.UUID) -> CloudCredential:
    return _credential(db, tenant_id, credential_id)


def access_team_options(db: Session, tenant_id: uuid.UUID) -> list[dict]:
    return team_options(db, tenant_id)


def create_credential(db: Session, fernet: Keys, tenant_id: uuid.UUID, body: CloudCredentialCreate) -> CloudCredential:
    name = body.name
    settings = _checked_settings(body.provider, body.settings)
    access_teams = check_access_teams(db, tenant_id, body.access_teams)
    with _unique_name(db):
        secret = _store_secret(db, fernet, tenant_id, name, body.secret)
        row = CloudCredential(
            tenant_id=tenant_id,
            name=name,
            provider=body.provider,
            settings=settings,
            secret_id=secret.id,
            access_teams=access_teams,
        )
        db.add(row)
        db.commit()
    return row


def update_credential(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, credential_id: uuid.UUID, body: CloudCredentialUpdate
) -> CloudCredential:
    row = _credential(db, tenant_id, credential_id)
    patch = body.model_dump(exclude_unset=True)
    if patch.get("name") is not None:
        row.name = patch["name"]
    if patch.get("settings") is not None:
        settings = _checked_settings(row.provider, patch["settings"])
        # A secret is only the secret of its own client or key: sent with another id, it would
        # fail at best, so the pair changes together.
        if cloud.identity_changed(row.provider, row.settings, settings) and patch.get("secret") is None:
            raise HTTPException(
                status_code=400,
                detail="Enter the secret again: it belongs to the client or access key id you changed",
            )
        row.settings = settings
    with _unique_name(db):
        if patch.get("secret") is not None:
            old = row.secret_id
            row.secret_id = _store_secret(db, fernet, tenant_id, row.name, patch["secret"]).id
            db.flush()
            db.delete(db.get(Secret, old))
        if "access_teams" in patch:
            row.access_teams = check_access_teams(db, tenant_id, patch["access_teams"], row.access_teams)
        db.commit()
    return row


def delete_credential(db: Session, tenant_id: uuid.UUID, credential_id: uuid.UUID) -> str:
    row = _credential(db, tenant_id, credential_id)
    in_use = _connections_using(db, row.id)
    if in_use:
        raise HTTPException(
            status_code=409,
            detail=f"Used by connections: {', '.join(in_use)}. Give them another sign-in first.",
        )
    stores = sorted(db.scalars(select(SecretStore.name).where(SecretStore.cloud_credential_id == row.id)))
    if stores:
        raise HTTPException(
            status_code=409,
            detail=f"Used by secret stores: {', '.join(stores)}. Give them another sign-in first.",
        )
    name, secret_id = row.name, row.secret_id
    with conflict(db, "A connection or a secret store now uses this credential; it was not deleted."):
        db.delete(row)
        db.flush()
        db.delete(db.get(Secret, secret_id))
        db.commit()
    return name


def test_credential(db: Session, fernet: Keys, tenant_id: uuid.UUID, credential_id: uuid.UUID) -> dict:
    # Signs in now, from the API, so the answer is on screen. Nothing is stored.
    row = _credential(db, tenant_id, credential_id)
    try:
        secret = fernet.decrypt(cast(Secret, db.get(Secret, row.secret_id)).ciphertext).decode()
    except InvalidToken:
        # FERRYMAN_SECRET_KEY changed since the secret was stored: it has to be entered again.
        return {
            "ok": False,
            "identity": None,
            "error": "The stored secret can't be decrypted with any key in FERRYMAN_SECRET_KEY; enter it again",
        }
    try:
        return {"ok": True, "identity": cloud.sign_in_as(row.provider, row.settings, secret), "error": None}
    except CloudError as exc:
        return {"ok": False, "identity": None, "error": str(exc)}
