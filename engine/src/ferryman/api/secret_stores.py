import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ferryman import secret_stores as stores
from ferryman.api import cloud_credentials
from ferryman.api.cloud_credentials import can_attach
from ferryman.api.connection_access import check_access_teams, team_options
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.principal import Principal
from ferryman.api.schemas import SecretStoreCreate, SecretStoreTest, SecretStoreUpdate
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.connection import Connection
from ferryman.db.models.secret_store import SecretStore
from ferryman.errors import CloudError, PipelineConfigError
from ferryman.secrets import Keys, db_then_env_resolver


def _store(db: Session, tenant_id: uuid.UUID, store_id: uuid.UUID, lock: bool = False) -> SecretStore:
    return get_in_tenant(db, SecretStore, store_id, tenant_id, "Secret store", lock=lock)


def _checked(check, *args):
    try:
        return check(*args)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _commit_unique(db: Session) -> None:
    with conflict(db, "A secret store with that name already exists"):
        db.commit()


def _credential(
    db: Session, actor: Principal, type_: str, sign_in: str, credential_id: uuid.UUID | None, *, changed: bool
) -> CloudCredential | None:
    # The cloud credential a store signs in with, checked: one of this organization's, of the
    # store's cloud, and the actor's to use when it is newly given or what it reads changes, as
    # on a connection.
    if sign_in == stores.HOST:
        if credential_id is not None:
            raise HTTPException(
                status_code=400, detail="A store signs in with the host's identity or a cloud credential, not both"
            )
        return None
    if credential_id is None:
        raise HTTPException(status_code=400, detail="Choose the cloud credential the store signs in with")
    credential = db.get(CloudCredential, credential_id)
    if credential is None or credential.tenant_id != actor.tenant_id:
        raise HTTPException(status_code=400, detail="Unknown cloud credential")
    if credential.provider != stores.CLOUDS[type_]:
        raise HTTPException(
            status_code=400, detail=f"{stores.TYPE_NAMES[type_]} signs in with an Azure cloud credential"
        )
    if changed and not can_attach(actor, credential.access_teams):
        raise HTTPException(
            status_code=403, detail=f"You don't have access to the cloud credential '{credential.name}'"
        )
    return credential


def connections_using(db: Session, tenant_id: uuid.UUID) -> dict[uuid.UUID, list[str]]:
    # Each store's connections, by name: those with a secret setting that names it. The reference
    # is in the connection's settings, so they are read; an organization's connections are few.
    using: dict[uuid.UUID, list[str]] = {}
    rows = db.execute(select(Connection.name, Connection.config).where(Connection.tenant_id == tenant_id))
    for name, config in sorted(rows, key=lambda row: row[0]):
        for store_id in {found[0] for found in stores.refs_in(config).values()}:
            using.setdefault(store_id, []).append(name)
    return using


def _named_for(db: Session, actor: Principal) -> dict[uuid.UUID, list[str]]:
    # connections_using, for who may see connections at all: their names are no part of a store.
    return connections_using(db, actor.tenant_id) if "connections:view" in actor.permissions else {}


def _serialize(db: Session, row: SecretStore, using: dict[uuid.UUID, list[str]]) -> dict:
    credential = db.get(CloudCredential, row.cloud_credential_id) if row.cloud_credential_id else None
    return {
        "id": row.id,
        "name": row.name,
        "type": row.type,
        "settings": row.settings,
        "sign_in": row.sign_in,
        "cloud_credential": (
            {"id": str(credential.id), "name": credential.name, "provider": credential.provider} if credential else None
        ),
        "allowed_names": row.allowed_names,
        "access_teams": row.access_teams,
        "connections": using.get(row.id, []),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _rows(db: Session, tenant_id: uuid.UUID) -> list[SecretStore]:
    return list(db.scalars(select(SecretStore).where(SecretStore.tenant_id == tenant_id).order_by(SecretStore.name)))


def list_stores(db: Session, actor: Principal) -> list[dict]:
    using = _named_for(db, actor)
    return [_serialize(db, row, using) for row in _rows(db, actor.tenant_id)]


def get_store(db: Session, actor: Principal, store_id: uuid.UUID) -> dict:
    return _serialize(db, _store(db, actor.tenant_id, store_id), _named_for(db, actor))


def access_team_options(db: Session, tenant_id: uuid.UUID) -> list[dict]:
    return team_options(db, tenant_id)


def usable_stores(db: Session, actor: Principal) -> list[SecretStore]:
    # The stores whose secrets the actor may name on a connection: as a cloud credential's
    # can_attach, so a key only one open to everyone.
    return [row for row in _rows(db, actor.tenant_id) if can_attach(actor, row.access_teams)]


def create_store(db: Session, actor: Principal, body: SecretStoreCreate) -> dict:
    settings = _checked(stores.check_settings, body.type, body.sign_in, body.settings)
    credential = _credential(db, actor, body.type, body.sign_in, body.cloud_credential_id, changed=True)
    row = SecretStore(
        tenant_id=actor.tenant_id,
        name=body.name,
        type=body.type,
        settings=settings,
        sign_in=body.sign_in,
        cloud_credential_id=credential.id if credential else None,
        allowed_names=_checked(stores.check_allowed_names, body.allowed_names),
        access_teams=check_access_teams(db, actor.tenant_id, body.access_teams),
    )
    db.add(row)
    _commit_unique(db)
    return _serialize(db, row, _named_for(db, actor))


def update_store(db: Session, actor: Principal, store_id: uuid.UUID, body: SecretStoreUpdate) -> dict:
    # Locked: a connection's save reads the names it gives out under the same lock.
    row = _store(db, actor.tenant_id, store_id, lock=True)
    patch = body.model_dump(exclude_unset=True)
    sign_in = patch.get("sign_in") or row.sign_in
    if "cloud_credential_id" in patch and patch.get("sign_in") is None:
        raise HTTPException(status_code=400, detail="Send sign_in with cloud_credential_id")
    settings = row.settings
    if patch.get("settings") is not None or sign_in != row.sign_in:
        settings = patch["settings"] if patch.get("settings") is not None else row.settings
        settings = _checked(stores.check_settings, row.type, sign_in, settings)
    allowed_names = row.allowed_names
    if patch.get("allowed_names") is not None:
        allowed_names = _checked(stores.check_allowed_names, patch["allowed_names"])
    credential_id = row.cloud_credential_id
    if patch.get("sign_in") is not None:
        credential_id = patch.get("cloud_credential_id") if sign_in == stores.CREDENTIAL else None
    # Which vault and which names decide what the credential's sign-in reads: changing either is
    # a use of the credential, as giving it is. A rename and the store's own teams are not.
    changed = (credential_id, settings, allowed_names) != (row.cloud_credential_id, row.settings, row.allowed_names)
    credential = _credential(db, actor, row.type, sign_in, credential_id, changed=changed)
    access_teams = row.access_teams
    if "access_teams" in patch:
        access_teams = check_access_teams(db, actor.tenant_id, patch["access_teams"], row.access_teams)
    # Written only now, every lookup done: one of them would flush a name already taken, and the
    # constraint's refusal would not be the 409 the commit below answers with.
    if patch.get("name") is not None:
        row.name = patch["name"]
    row.settings, row.allowed_names, row.sign_in, row.access_teams = settings, allowed_names, sign_in, access_teams
    row.cloud_credential_id = credential.id if credential else None
    _commit_unique(db)
    return _serialize(db, row, _named_for(db, actor))


def delete_store(db: Session, actor: Principal, store_id: uuid.UUID) -> str:
    # Locked, as a connection's save locks the store it names: one of the two sees the other.
    row = _store(db, actor.tenant_id, store_id, lock=True)
    if connections_using(db, actor.tenant_id).get(row.id):
        named = _named_for(db, actor).get(row.id)
        which = f": {', '.join(named)}" if named else ""
        raise HTTPException(
            status_code=409,
            detail=f"Connections read a secret from it{which}. Give them another secret first.",
        )
    name = row.name
    db.delete(row)
    db.commit()
    return name


def usable_credentials(db: Session, actor: Principal) -> list[dict]:
    clouds = set(stores.CLOUDS.values())
    return [
        {"id": str(c.id), "name": c.name, "provider": c.provider}
        for c in cloud_credentials.usable_credentials(db, actor)
        if c.provider in clouds
    ]


def test_store(db: Session, fernet: Keys, tenant_id: uuid.UUID, store_id: uuid.UUID, body: SecretStoreTest) -> dict:
    # Signs in now, from the API, and reads the named secret when one is given, so the answer is
    # on screen. The value is dropped here: nothing is stored or returned.
    row = _store(db, tenant_id, store_id)
    name = body.secret_name
    if name is not None and not stores.gives_out(row.allowed_names, name):
        return {"ok": False, "read": None, "error": f"The store doesn't give out the secret '{name}'"}
    try:
        token = stores.token_for(row, db, db_then_env_resolver(db, fernet))
        if name is None:
            return {"ok": True, "read": None, "error": None}
        stores.read_secret(row.name, dict(row.settings), token, name)
    except (CloudError, PipelineConfigError, ConnectionError) as exc:
        return {"ok": False, "read": None, "error": str(exc)}
    return {"ok": True, "read": name, "error": None}
