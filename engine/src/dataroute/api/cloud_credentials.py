import uuid

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from dataroute import cloud
from dataroute.api.connection_access import check_access_roles, role_options
from dataroute.api.principal import API_KEY, Principal
from dataroute.db.models.cloud_credential import CloudCredential
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.secret import Secret
from dataroute.db.models.source_config import SourceConfig
from dataroute.enums import UserRole


def _credential(db, tenant_id, credential_id) -> CloudCredential:
    try:
        cid = uuid.UUID(str(credential_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Cloud credential not found")
    row = db.get(CloudCredential, cid)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Cloud credential not found")
    return row


def _checked_settings(provider: str, settings: dict) -> dict:
    try:
        return cloud.check_settings(provider, settings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _store_secret(db, fernet, tenant_id, name: str, value: str) -> Secret:
    secret = Secret(tenant_id=tenant_id, name=f"cloud:{name}", ciphertext=fernet.encrypt(value.encode()))
    db.add(secret)
    db.flush()
    return secret


def _commit_unique(db) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A cloud credential with that name already exists")


def can_attach(actor: Principal, access_roles: list | None) -> bool:
    # Whether the actor may give a connection this credential, or repoint one that has it. As a
    # connection's access_roles, except that a key may only use one open to every role: cloud
    # credentials are never a key's to manage.
    if access_roles is None:
        return True
    if actor.kind == API_KEY:
        return False
    role = actor.user.role
    return role == UserRole.ADMIN.value or role in access_roles


def usable_credentials(db, actor: Principal) -> list[CloudCredential]:
    return [c for c in list_credentials(db, actor.tenant_id) if can_attach(actor, c.access_roles)]


def _connections_using(db, credential_id) -> list[str]:
    names = []
    for model in (SourceConfig, DestinationConfig):
        names += db.scalars(select(model.name).where(model.cloud_credential_id == credential_id))
    return sorted(names)


def list_credentials(db, tenant_id) -> list[CloudCredential]:
    return db.scalars(
        select(CloudCredential).where(CloudCredential.tenant_id == tenant_id).order_by(CloudCredential.name)
    ).all()


def get_credential(db, tenant_id, credential_id) -> CloudCredential:
    return _credential(db, tenant_id, credential_id)


def access_role_options(db, tenant_id) -> list[dict]:
    return role_options(db, tenant_id)


def create_credential(db, fernet, tenant_id, body) -> CloudCredential:
    name = body.name.strip()
    settings = _checked_settings(body.provider, body.settings)
    access_roles = check_access_roles(db, tenant_id, body.access_roles)
    secret = _store_secret(db, fernet, tenant_id, name, body.secret)
    row = CloudCredential(
        tenant_id=tenant_id, name=name, provider=body.provider, settings=settings,
        secret_id=secret.id, access_roles=access_roles,
    )
    db.add(row)
    _commit_unique(db)
    return row


def update_credential(db, fernet, tenant_id, credential_id, body) -> CloudCredential:
    row = _credential(db, tenant_id, credential_id)
    patch = body.model_dump(exclude_unset=True)
    if patch.get("name") is not None:
        row.name = patch["name"].strip()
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
    if patch.get("secret") is not None:
        old = row.secret_id
        row.secret_id = _store_secret(db, fernet, tenant_id, row.name, patch["secret"]).id
        db.flush()
        db.delete(db.get(Secret, old))
    if "access_roles" in patch:
        row.access_roles = check_access_roles(db, tenant_id, patch["access_roles"])
    _commit_unique(db)
    return row


def delete_credential(db, tenant_id, credential_id) -> str:
    row = _credential(db, tenant_id, credential_id)
    in_use = _connections_using(db, row.id)
    if in_use:
        raise HTTPException(
            status_code=409,
            detail=f"Used by connections: {', '.join(in_use)}. Give them another sign-in first.",
        )
    name, secret_id = row.name, row.secret_id
    try:
        db.delete(row)
        db.flush()
        db.delete(db.get(Secret, secret_id))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A connection now uses this credential; it was not deleted.")
    return name


def test_credential(db, fernet, tenant_id, credential_id) -> dict:
    # Signs in now, from the API, so the answer is on screen. Nothing is stored.
    row = _credential(db, tenant_id, credential_id)
    try:
        secret = fernet.decrypt(db.get(Secret, row.secret_id).ciphertext).decode()
    except InvalidToken:
        # DATAROUTE_SECRET_KEY changed since the secret was stored: it has to be entered again.
        return {
            "ok": False, "identity": None,
            "error": "The stored secret can't be decrypted with any key in DATAROUTE_SECRET_KEY; enter it again",
        }
    try:
        return {"ok": True, "identity": cloud.sign_in_as(row.provider, row.settings, secret), "error": None}
    except cloud.CloudError as exc:
        return {"ok": False, "identity": None, "error": str(exc)}
