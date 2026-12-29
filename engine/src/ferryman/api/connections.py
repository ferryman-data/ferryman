import dataclasses
import hashlib
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import cast

from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from ferryman import cloud, jobs, run_limits, secret_stores
from ferryman.api.cloud_credentials import can_attach
from ferryman.api.connection_access import check_access_teams, require_use, usable_connections
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.places import (
    assert_not_its_source,
    lock_database,
    moved,
    others_writing,
    same_name,
    target_label,
    targets_on,
)
from ferryman.api.principal import API_KEY, Principal
from ferryman.api.queued import cancel_queued
from ferryman.api.schemas import ConnectionCheck, ConnectionCreate, ConnectionUpdate
from ferryman.checkpoints import latest_checkpoint
from ferryman.connection_state import pipeline_is_held
from ferryman.connectors.base import FAILED, PASSED, BaseSource, close_quietly
from ferryman.connectors.registry import get_registry
from ferryman.connectors.validation import (
    CONNECTION_ROLES,
    apply_namespace,
    check_name_lengths,
    check_target_table,
    checked_read_options,
    connection_schema,
    database_of,
    declared_keys,
    effective_namespace,
    effective_target,
    validate_connector_config,
)
from ferryman.db.models.api_key import ApiKey
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.secret import Secret
from ferryman.db.models.secret_store import SecretStore
from ferryman.db.session import database_now
from ferryman.enums import (
    ACTIVE_RUN_STATUSES,
    CHANGE_READS,
    CancelCause,
    ConnectionStatus,
    DeleteStrategy,
    DiscoveryMode,
    PipelineStatus,
    ReadStrategy,
)
from ferryman.errors import PipelineConfigError
from ferryman.secrets import (
    Keys,
    SecretResolver,
    check_sign_in,
    db_then_env_resolver,
    resolve_connection,
    resolve_stored,
    secret_fields,
)
from ferryman.slots import unused_slots


def _connector_for(role: str, connector: str, **settings):
    # settings: what the connector is made with (a source's read settings and how it discovers).
    registry = get_registry()
    getter = {"source": registry.get_source, "destination": registry.get_destination}.get(role)
    if getter is None:
        raise HTTPException(status_code=400, detail=f"Invalid role: {role}")
    try:
        return getter(connector, **settings)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"Unknown {role} connector: {connector}")


def _connectors_for(connector: str, roles) -> dict:
    # The connector for each of a connection's roles, in CONNECTION_ROLES order; the first
    # also answers for its sign-in, which every role of a connector shares.
    return {role: _connector_for(role, connector) for role in CONNECTION_ROLES if role in roles}


def _settings(config: dict, config_schema: dict) -> dict:
    # The declared non-secret fields (connectors ignore anything else). Unset, null and ""
    # are the same setting: the SPA omits empty optionals on save.
    declared = set(config_schema.get("properties", {})) - secret_fields(config_schema)
    return {k: v for k, v in config.items() if k in declared and v not in (None, "")}


def _store_secrets(
    config: dict,
    config_schema: dict,
    actor: Principal,
    fernet: Keys,
    db: Session,
    existing: dict | None = None,
    *,
    lock: bool = True,
) -> dict:
    # Replace x-secret plaintext values with kv:<secret-id-hex>; the ciphertext lives in
    # the secrets table. A kv: value is accepted only as this connection's own unchanged
    # ref: a client-chosen ref would let anyone point a connection at a secret they
    # cannot read. The ref is kept only while every other setting is unchanged, or
    # whoever can edit the connection repoints host (or sslmode, driver, ...) and the
    # stored secret is sent wherever they chose.
    # A value naming a secret in a secret store (store:<id>/<name>) is a client's to choose,
    # within what the store gives out and to whom (_check_store_secret): newly named, or kept
    # while another setting changes, it is checked, since either sends the secret somewhere new.
    # lock: a save's check holds the store's row; a check that saves nothing takes no lock.
    secrets = secret_fields(config_schema)
    settings_changed = existing is not None and (_settings(config, config_schema) != _settings(existing, config_schema))
    out = dict(config)
    # Stores are locked in the order of their ids, whatever settings name them: two saves that
    # name the same two stores never wait on each other.
    named = {name: found for name in secrets if (found := secret_stores.parse(out.get(name))) is not None}
    for name, in_store in sorted(named.items(), key=lambda item: (item[1][0].hex, item[0])):
        if existing is None or existing.get(name) != out[name] or settings_changed:
            _check_store_secret(db, actor, name, *in_store, lock=lock)
    for name in secrets:
        val = out.get(name)
        if not isinstance(val, str) or not val or name in named:
            continue
        if val.startswith("store:"):
            # Never stored as a typed secret: a reference with a name no vault has (an underscore)
            # would be sent to the database as its password.
            raise HTTPException(
                status_code=400,
                detail=f"{name}: a secret store's secret is named with letters, digits and hyphens only",
            )
        if val.startswith("kv:"):
            if existing is None or existing.get(name) != val:
                raise HTTPException(
                    status_code=400,
                    detail=f"{name}: a secret reference cannot be set directly; enter the value",
                )
            if settings_changed:
                raise HTTPException(
                    status_code=400,
                    detail=f"{name}: re-enter the value; connection settings changed",
                )
            continue
        secret = Secret(tenant_id=actor.tenant_id, name=name, ciphertext=fernet.encrypt(val.encode()))
        db.add(secret)
        db.flush()
        out[name] = f"kv:{secret.id.hex}"
    return out


def _check_store_secret(
    db: Session, actor: Principal, setting: str, store_id: uuid.UUID, secret_name: str, *, lock: bool = True
) -> None:
    # A reference reads whatever the store's identity can, and the connection sends it to the
    # host its settings name: so only a store of this organization, one the actor's teams were
    # given, and only a name it gives out. A save checks under the store's lock, which its delete
    # and its edit take: a reference is never saved to a store deleted meanwhile. A connection's
    # check saves nothing and reads the vault before it ends, so it takes none.
    store = db.get(SecretStore, store_id, with_for_update=lock, populate_existing=True)
    if store is None or store.tenant_id != actor.tenant_id:
        raise HTTPException(status_code=400, detail=f"{setting}: unknown secret store")
    if not can_attach(actor, store.access_teams):
        raise HTTPException(status_code=403, detail=f"You don't have access to the secret store '{store.name}'")
    if not secret_stores.gives_out(store.allowed_names, secret_name):
        raise HTTPException(
            status_code=400,
            detail=f"{setting}: the secret store '{store.name}' doesn't give out the secret '{secret_name}'",
        )


def _secret_refs(config: dict) -> set[uuid.UUID]:
    refs = set()
    for value in config.values():
        if isinstance(value, str) and value.startswith("kv:"):
            try:
                refs.add(uuid.UUID(value[len("kv:") :]))
            except ValueError:
                pass  # a legacy kv:<name> env reference, not a secrets row
    return refs


def _drop_unreferenced_secrets(db: Session, tenant_id: uuid.UUID, candidates: set[uuid.UUID]) -> None:
    # A secret leaves a connection when its password is replaced or the connection is
    # deleted; without this the ciphertext stayed decryptable forever. Rows written before
    # refs were tied to one connection may be shared, so keep any still referenced.
    if not candidates:
        return
    db.flush()
    in_use = set()
    for config in db.scalars(select(Connection.config).where(Connection.tenant_id == tenant_id)):
        in_use |= _secret_refs(config)
    orphaned = candidates - in_use
    if orphaned:
        db.execute(sa_delete(Secret).where(Secret.tenant_id == tenant_id, Secret.id.in_(orphaned)))


def _database_key(row: Connection) -> str:
    # Equal for connections that reach one database (validation.database_of), so the wizard can
    # tell a pipeline's ends share one without the rule; the connection's own id when its
    # connector declares no database_settings or is no longer installed.
    try:
        here = database_of(_connector_for(row.roles[0], row.connector), row.config)
    except HTTPException:
        here = None
    if here is None:
        return str(row.id)
    return hashlib.sha256(json.dumps(here).encode()).hexdigest()[:32]


def _where(row: Connection) -> tuple[str | None, str | None]:
    # Where a connection points, for lists: its first database setting (the host, as
    # database_of takes it: host, server, account) and the namespace it sets, if any. The
    # connector names the settings, so a list never hard-codes one connector's keys (#139).
    try:
        connector = _connector_for(row.roles[0], row.connector)
    except HTTPException:
        return None, None
    server = next(iter(connector.database_settings), None)
    namespace = connector.namespace_key

    def value(key):
        v = row.config.get(key) if key else None
        return str(v) if v not in (None, "") else None

    return value(server), value(namespace)


def _store_names(db: Session, row: Connection) -> dict[uuid.UUID, str]:
    ids = {store_id for store_id, _ in secret_stores.refs_in(row.config).values()}
    if not ids:
        return {}
    found = db.execute(
        select(SecretStore.id, SecretStore.name).where(SecretStore.tenant_id == row.tenant_id, SecretStore.id.in_(ids))
    )
    return {store_id: name for store_id, name in found}


def _serialize(
    row: Connection, credential: CloudCredential | None = None, stores: dict[uuid.UUID, str] | None = None
) -> dict:
    # stores: the names of the secret stores its settings read from, shown to everyone who sees
    # the connection, as its cloud credential's name is.
    server, namespace = _where(row)
    return {
        "store_secrets": [
            {"setting": setting, "store_id": str(store_id), "store_name": (stores or {}).get(store_id), "secret": name}
            for setting, (store_id, name) in sorted(secret_stores.refs_in(row.config).items())
        ],
        "id": str(row.id),
        "name": row.name,
        "roles": row.roles,
        "connector": row.connector,
        "config": row.config,
        "database_key": _database_key(row),
        "server": server,
        "namespace": namespace,
        "access_teams": row.access_teams,
        "max_concurrent_runs": row.max_concurrent_runs,
        "status": row.status.value,
        "cloud_credential": (
            {"id": str(credential.id), "name": credential.name, "provider": credential.provider}
            if credential is not None
            else None
        ),
    }


def _with_credential(db: Session, row: Connection) -> dict:
    credential = db.get(CloudCredential, row.cloud_credential_id) if row.cloud_credential_id else None
    return _serialize(row, credential, _store_names(db, row))


def _cloud_sign_in(
    db: Session, actor: Principal, connector, config: dict, credential_id: uuid.UUID | None, *, changed: bool
):
    # The credential a connection is to sign in with, checked: one of this organization's, of a
    # cloud the connector can sign in to, and allowed to send its token where the config points.
    # Giving it to a connection, or repointing a connection that has it, sends a token wherever
    # the config says, so it takes the right to use the credential (changed), as a password's
    # re-entry does. Without one, what a password sign-in needs (check_sign_in).
    try:
        check_sign_in(connector, config, by_cloud=credential_id is not None)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if credential_id is None:
        return None
    credential = db.get(CloudCredential, credential_id)
    if credential is None or credential.tenant_id != actor.tenant_id:
        raise HTTPException(status_code=400, detail="Unknown cloud credential")
    problem = cloud.sign_in_problem(connector.cloud_database, credential.provider, config)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    if changed and not can_attach(actor, credential.access_teams):
        raise HTTPException(
            status_code=403, detail=f"You don't have access to the cloud credential '{credential.name}'"
        )
    return credential


def create_connection(db: Session, fernet: Keys, actor: Principal, payload: ConnectionCreate) -> dict:
    tenant_id = actor.tenant_id
    connectors = _connectors_for(payload.connector, payload.roles)
    connector = next(iter(connectors.values()))
    schema = connection_schema(connectors)
    try:
        validate_connector_config(connector, payload.config, schema)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    credential = _cloud_sign_in(db, actor, connector, payload.config, payload.cloud_credential_id, changed=True)
    stored = _store_secrets(payload.config, schema, actor, fernet, db)
    row = Connection(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name=payload.name,
        connector=payload.connector,
        config=stored,
        is_source="source" in connectors,
        is_destination="destination" in connectors,
        access_teams=check_access_teams(db, tenant_id, payload.access_teams),
        cloud_credential_id=credential.id if credential else None,
        max_concurrent_runs=payload.max_concurrent_runs,
    )
    db.add(row)
    with _named(db, row.name):
        # Inside: reading the key flushes the new row, which is where a taken name is met.
        _keep_for_its_key(db, actor, row)
        db.commit()
    db.refresh(row)
    return _serialize(row, credential, _store_names(db, row))


def _keep_for_its_key(db: Session, actor: Principal, row: Connection) -> None:
    # A key that makes a connection restricted to teams, or restricts one it could use, may go
    # on using it (#425): a key's restricted connections are otherwise a list fixed when the key
    # was made, so files applied with it would lock it out of what it just made. It gave the
    # credentials itself, or could use them already: it gains nothing it did not have. In the
    # transaction that restricts it, so a dry run, rolled back, gives nothing.
    if actor.kind != API_KEY or row.access_teams is None:
        return
    # Read afresh under its lock, as _find_row reads a connection: two saves by one key each add
    # to the list the other left.
    key = db.get(ApiKey, actor.id, with_for_update=True, populate_existing=True)
    if key is not None and str(row.id) not in (key.connection_ids or []):
        key.connection_ids = sorted({*(key.connection_ids or []), str(row.id)})


def _named(db: Session, name: str):
    # The name is the organization's to give once. Any flush in the block can be the first to
    # meet the constraint: a query autoflushes, and so do replaced secrets.
    return conflict(db, f"A connection named {name} already exists")


def list_connections(db: Session, tenant_id: uuid.UUID) -> list[dict]:
    credentials: dict[uuid.UUID | None, CloudCredential] = {
        c.id: c for c in db.scalars(select(CloudCredential).where(CloudCredential.tenant_id == tenant_id))
    }
    stores = {
        store_id: name
        for store_id, name in db.execute(
            select(SecretStore.id, SecretStore.name).where(SecretStore.tenant_id == tenant_id)
        )
    }
    return [
        _serialize(row, credentials.get(row.cloud_credential_id), stores)
        for row in db.scalars(select(Connection).where(Connection.tenant_id == tenant_id))
    ]


def _find_row(db: Session, tenant_id: uuid.UUID, conn_id: uuid.UUID, lock: bool = False) -> Connection:
    # Locked, and read again past the identity map (the route's access check loaded it): an edit
    # works out what it moves from settings no other edit or pipeline create can change meanwhile.
    return get_in_tenant(db, Connection, conn_id, tenant_id, "Connection", lock=lock)


_ACTIVE, _PAUSED, _DISABLED = ConnectionStatus.ACTIVE, ConnectionStatus.PAUSED, ConnectionStatus.DISABLED
# As a pipeline's (pipelines._TRANSITIONS): repeating an action is not an error, and a disabled
# connection is enabled, never resumed.
_STATUS_ACTIONS = {
    "pause": ({_ACTIVE, _PAUSED}, _PAUSED),
    "resume": ({_ACTIVE, _PAUSED}, _ACTIVE),
    "disable": ({_ACTIVE, _PAUSED, _DISABLED}, _DISABLED),
    "enable": ({_ACTIVE, _DISABLED}, _ACTIVE),
}


def set_status(db: Session, actor: Principal, conn_id: uuid.UUID, action: str) -> dict:
    # The connection's own state (#484). Nothing is written to its pipelines: the scheduler and
    # the workers read the connection (connection_state), so a pipeline that was paused or
    # disabled itself is as it was when the connection comes back.
    row = _find_row(db, actor.tenant_id, conn_id, lock=True)
    # Again, on the row as locked, as an edit checks it.
    require_use(db, actor, conn_id)
    allowed_from, status = _STATUS_ACTIONS[action]
    if row.status not in allowed_from:
        raise HTTPException(status_code=409, detail=f"Cannot {action} a {row.status.value.lower()} connection")
    was_held = row.status != _ACTIVE
    row.status = status
    if was_held and status == _ACTIVE:
        db.flush()
        # Its pipelines are locked before who else holds them is read: two connections of one
        # pipeline resumed at once each saw the other still held, uncommitted, and neither moved
        # the SLA's start. The second now waits here for the first, and reads it as committed.
        # Connection, then pipelines in id order, as an edit takes them.
        _lock_pipelines(
            db,
            db.scalars(
                select(Pipeline).where(
                    or_(Pipeline.source_config_id == row.id, Pipeline.destination_config_id == row.id)
                )
            ).all(),
        )
        # Their SLA counts from here, as a resumed pipeline's does: time held isn't lateness.
        # Only pipelines that are themselves active and that nothing else still holds.
        db.execute(
            update(Pipeline)
            .where(
                or_(Pipeline.source_config_id == row.id, Pipeline.destination_config_id == row.id),
                Pipeline.status == PipelineStatus.ACTIVE,
                ~pipeline_is_held(),
            )
            .values(sla_since=datetime.now(timezone.utc))
            .execution_options(synchronize_session=False)
        )
    db.commit()
    db.refresh(row)
    return _with_credential(db, row)


def get_connection(db: Session, tenant_id: uuid.UUID, conn_id: uuid.UUID) -> dict:
    return _with_credential(db, _find_row(db, tenant_id, conn_id))


def _edited(db: Session, fernet: Keys, actor: Principal, row: Connection, payload, roles, *, lock: bool = True):
    # An edit as it would be saved: its connectors, its cloud credential, and its settings with
    # every secret stored (flushed, not committed). The one place an edit's secrets are worked
    # out, for the save and for the check before it (#288): a stored secret is kept only for the
    # connection it belongs to and only while no other setting changed, so neither sends one to a
    # host just typed.
    connectors = _connectors_for(row.connector, roles)
    connector = next(iter(connectors.values()))
    schema = connection_schema(connectors)
    secrets = secret_fields(schema)
    # Omitted keeps the credential; an explicit null goes back to a password.
    credential_id = (
        payload.cloud_credential_id if "cloud_credential_id" in payload.model_fields_set else row.cloud_credential_id
    )
    if credential_id is None:
        # An omitted secret field means "keep the stored one" (it was deleted). It is merged as
        # the stored ref, so _store_secrets still demands re-entry if any setting changed.
        config = {**{k: v for k, v in row.config.items() if k in secrets}, **payload.config}
    else:
        # A stored password sent back unchanged is dropped: the credential replaces it.
        config = {k: v for k, v in payload.config.items() if not (k in secrets and v == row.config.get(k))}
    try:
        validate_connector_config(connector, config, schema)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    changed = credential_id != row.cloud_credential_id or (_settings(config, schema) != _settings(row.config, schema))
    credential = _cloud_sign_in(db, actor, connector, config, credential_id, changed=changed)
    stored = _store_secrets(config, schema, actor, fernet, db, existing=row.config, lock=lock)
    return connectors, credential, stored


def _run_checks(connectors: dict, resolved: dict) -> dict:
    # Each role connects, then says what its credentials may do there (access_checks). A role
    # that doesn't connect is asked nothing more. Nothing here changes a database, and no
    # transaction of ours is open while a connector is.
    checks: list[dict] = []
    for role, connector in connectors.items():

        def said(check, outcome, detail=None, fix=None, role: str = role) -> None:
            checks.append({"role": role, "check": check, "outcome": outcome, "detail": detail, "fix": fix})

        try:
            # Not only Exception, as the executor: a Rust panic inside a connector's library
            # (delta-rs) is a BaseException, and is a failed check, never a 500.
            try:
                connector.connect(resolved[role])
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                said("Connects", FAILED, str(exc))
                continue
            said("Connects", PASSED)
            try:
                for c in connector.access_checks():
                    said(c.check, c.outcome, c.detail, c.fix)
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                said("What it may do", FAILED, f"Could not ask: {exc}")
        finally:
            close_quietly(connector)
    return {"ok": not any(c["outcome"] == FAILED for c in checks), "checks": checks}


def check_connection(db: Session, fernet: Keys, actor: Principal, payload: ConnectionCheck) -> dict:
    # What a save of this connection would connect with, checked, and nothing saved (#288). Its
    # secrets are worked out exactly as the save works them out, inside a transaction that is
    # rolled back before anything connects: no row is locked and nothing is held while it does.
    tenant_id = actor.tenant_id
    try:
        if payload.connection_id is None:
            connectors = _connectors_for(cast(str, payload.connector), payload.roles)
            connector = next(iter(connectors.values()))
            schema = connection_schema(connectors)
            try:
                validate_connector_config(connector, payload.config, schema)
            except PipelineConfigError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            credential = _cloud_sign_in(db, actor, connector, payload.config, payload.cloud_credential_id, changed=True)
            stored = _store_secrets(payload.config, schema, actor, fernet, db, lock=False)
        else:
            row = _find_row(db, tenant_id, payload.connection_id)
            roles = payload.roles if payload.roles is not None else row.roles
            connectors, credential, stored = _edited(db, fernet, actor, row, payload, roles, lock=False)
        credential_id = credential.id if credential else None
        try:
            resolved = {
                role: resolve_stored(db, fernet, stored, credential_id, connector=c, tenant_id=tenant_id)
                for role, c in connectors.items()
            }
        except Exception as exc:
            return {"ok": False, "checks": [_refused(next(iter(connectors)), exc)]}
    finally:
        db.rollback()
    return _run_checks(connectors, resolved)


def _refused(role: str, exc: Exception) -> dict:
    return {"role": role, "check": "Connects", "outcome": FAILED, "detail": str(exc), "fix": None}


def update_connection(
    db: Session, fernet: Keys, actor: Principal, conn_id: uuid.UUID, payload: ConnectionUpdate, dry_run: bool = False
) -> dict:
    # The connector is immutable; name, roles and config change. Secret fields kept as their
    # existing kv: ref pass straight through _store_secrets; a new plaintext value is re-encrypted.
    # Roles are not settings: adding or dropping one sends the credentials nowhere new.
    tenant_id = actor.tenant_id
    row = _find_row(db, tenant_id, conn_id, lock=True)
    # Again, on the row as locked: the route checked it before an edit restricting it committed.
    require_use(db, actor, conn_id)
    new_limit = (
        "max_concurrent_runs" in payload.model_fields_set and payload.max_concurrent_runs != row.max_concurrent_runs
    )
    if new_limit:
        # The lock a claim counts under, held to the commit or rollback: a claim that read the old
        # limit commits before this does, and none reads a limit this is about to replace. Taken
        # here, before anything below touches a run: a claim holds it and then updates its run, so
        # a save that canceled a run first and asked for it second would deadlock with one.
        run_limits.lock(db, [row.id])
    roles = payload.roles if payload.roles is not None else row.roles
    if "destination" in set(row.roles) - set(roles):
        _refuse_sql_steps(db, row, "or keep it a destination")
    for role in set(row.roles) - set(roles):
        in_use = _pipelines_using(db, role, row.id)
        if in_use:
            raise HTTPException(
                status_code=409,
                detail=f"Used as a {role} by pipelines: {', '.join(sorted(in_use))}. "
                f"Delete them first, or keep it a {role}.",
            )
    connectors, credential, stored = _edited(db, fernet, actor, row, payload, roles)
    replaced = _secret_refs(row.config) - _secret_refs(stored)
    _check_namespaces(db, row, stored, connectors)
    moving = moved(db, row, row.config, stored, connectors)
    _lock_pipelines(db, [p for p, _ in moving])
    restarting = [p for p, _ in moving if p.read_strategy != ReadStrategy.FULL_LOAD]
    _check_repoint(db, actor, moving, restarting)
    if payload.confirmed_restarts is not None and set(payload.confirmed_restarts) != {p.id for p in restarting}:
        raise HTTPException(
            status_code=409,
            detail="The pipelines this change restarts are not the ones confirmed: look at the change again.",
        )
    # Only a source that keeps slots (Postgres) leaves one behind, and only on another database:
    # on the same one (another schema) the pipeline's next run takes its slot back. Every moved
    # source pipeline is cleaned up after, not only the CDC ones: one switched off CDC may not have
    # had the run that drops its slot yet.
    src = connectors.get("source")
    slots_left = (
        {p.id for p, ends in moving if "source" in ends}
        if src is not None
        and type(src).drop_slots is not BaseSource.drop_slots
        and database_of(src, row.config, exact=True) != database_of(src, stored, exact=True)
        else set()
    )
    restarted = [
        {
            "id": str(p.id),
            "name": p.name,
            "ends": ends,
            "drops_slot": p.id in slots_left and p.read_strategy == ReadStrategy.CDC,
            # Its restart snapshots the new source whole, and HARD_DELETE then deletes the rows
            # the destination has that it doesn't.
            "deletes_missing": p.read_strategy in CHANGE_READS and p.delete_strategy == DeleteStrategy.HARD_DELETE,
        }
        for p, ends in moving
        if p in restarting
    ]
    # Read now: the old password's secret is deleted with this commit.
    old_slots = None if dry_run else _old_slots(db, fernet, row, slots_left, restarted)
    with _named(db, payload.name):
        row.name = payload.name
        row.is_source = "source" in connectors
        row.is_destination = "destination" in connectors
        row.config = stored
        row.cloud_credential_id = credential.id if credential else None
        if "access_teams" in payload.model_fields_set:
            row.access_teams = check_access_teams(db, tenant_id, payload.access_teams, row.access_teams)
            _keep_for_its_key(db, actor, row)
        # Not a setting of where it points: it moves no pipeline and needs no secret again. It
        # applies to the next claim, and stops no run already going.
        if new_limit:
            row.max_concurrent_runs = payload.max_concurrent_runs
        _drop_unreferenced_secrets(db, tenant_id, replaced)
        _check_new_places(db, row, connectors, moving)
        # The clock runs are queued by (database_now): since_move compares the two.
        moved_at = database_now(db)
        now = moved_at.isoformat()
        for p in restarting:
            # Marked, so the restart API won't cancel it or swap in a run from the old place.
            p.restart_from = {"from": "start", "set_at": now, "because": "connection"}
            p.restart_id = uuid.uuid4()
        for p, _ in moving:
            # The columns it found missing, and a capped pass's progress, were the old place's,
            # as is every checkpoint before now, whichever strategy reads it later.
            p.columns_not_in_source = None
            p.backfill = None
            p.moved_at = moved_at
        if dry_run:
            # Every check above has run, a name clash included; what it would do is all that's
            # kept, so the form can ask before a change that restarts pipelines.
            db.flush()
            db.rollback()
            unchanged = _with_credential(db, _find_row(db, tenant_id, conn_id))
            return {**unchanged, "restarted": restarted, "warnings": []}
        db.commit()
    db.refresh(row)
    return {
        **_serialize(row, credential, _store_names(db, row)),
        "restarted": restarted,
        "warnings": _drop_old_slots(db, old_slots),
    }


def _lock_pipelines(db: Session, pipelines) -> None:
    # Which ones restart, and whether a restart from a past run is pending, are read from rows
    # locked and read afresh: a behavior edit or a restart request takes the same lock, so one
    # landing meanwhile either commits first and is seen, or waits for this one and finds
    # moved_at set. Read unlocked, a FULL_LOAD to INCREMENTAL edit made mid-move left the
    # pipeline unrestarted, with a restart from an old-place run it was given meanwhile (#165).
    # What moved is fixed by the pipeline's stream and places, which can't be edited. NO KEY
    # UPDATE, which those FOR UPDATE locks still wait on, but a run's insert doesn't: its foreign
    # key check takes KEY SHARE, and a scheduler insert held up behind the move kept a queued_at
    # from before moved_at for a run that read the new place, whose checkpoint was then discarded.
    ids = sorted(p.id for p in pipelines)
    if ids:
        db.scalars(
            select(Pipeline)
            .where(Pipeline.id.in_(ids))
            .order_by(Pipeline.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        ).all()


def _check_repoint(db: Session, actor: Principal, moving, restarting) -> None:
    # Moving a pipeline's source or destination restarts it from the beginning (#130): its
    # watermark and checkpoint describe the old place. That is a pipeline change, so it needs
    # pipelines:update, and like a restart it waits for a run in progress.
    if restarting and "pipelines:update" not in actor.permissions:
        raise HTTPException(
            status_code=403,
            detail="Missing permission: pipelines:update. This change restarts pipelines from the "
            f"beginning: {', '.join(p.name for p in restarting)}",
        )
    if not moving:
        return
    # A move changes each pipeline it moves, restarted or not, which takes the use of both its
    # connections (#525): someone with only this one doesn't move a pipeline on another's.
    usable = usable_connections(
        db, actor, {c for p, _ in moving for c in (p.source_config_id, p.destination_config_id)}
    )
    closed = [
        p.name
        for p, _ in moving
        if not (usable.get(str(p.source_config_id)) and usable.get(str(p.destination_config_id)))
    ]
    if closed:
        raise HTTPException(
            status_code=403,
            detail=f"This change moves pipelines on a connection you don't have access to: {', '.join(sorted(closed))}",
        )
    # A retry waiting out its backoff would read or write the old place: the move replaces it.
    cancel_queued(
        db,
        [p.id for p, _ in moving],
        "Canceled: the pipeline's connection was changed",
        cause=CancelCause.MOVE,
        waiting_only=True,
    )
    busy = db.scalars(
        select(Pipeline.name)
        .join(PipelineRun, PipelineRun.pipeline_id == Pipeline.id)
        .where(Pipeline.id.in_([p.id for p, _ in moving]), PipelineRun.status.in_(ACTIVE_RUN_STATUSES))
        .order_by(Pipeline.name)
    ).all()
    if busy:
        raise HTTPException(
            status_code=409,
            detail=f"This change moves pipelines with a run in progress: {', '.join(busy)}. "
            "Wait for those runs or cancel them, then save again.",
        )


def _check_namespaces(db: Session, row: Connection, new_config, connectors) -> None:
    # A pipeline that names its own namespace runs only while the connection leaves it unset or
    # sets the same one (validation.apply_namespace). An edit that sets another would end every
    # run CONFIG_ERROR without moving the pipeline, so it is refused here, as create refuses it.
    pipelines = db.scalars(
        select(Pipeline)
        .where(
            Pipeline.tenant_id == row.tenant_id,
            or_(Pipeline.source_config_id == row.id, Pipeline.destination_config_id == row.id),
        )
        .order_by(Pipeline.name)
    )
    for p in pipelines:
        ends = [
            (connectors.get("source"), (p.read_config or {}).get("namespace"), p.source_config_id),
            (connectors.get("destination"), (p.target_config or {}).get("namespace"), p.destination_config_id),
        ]
        for connector, namespace, conn_id in ends:
            if connector is None or conn_id != row.id:
                continue
            try:
                apply_namespace(connector, new_config, namespace)
            except PipelineConfigError as exc:
                raise HTTPException(status_code=409, detail=f"After this change {p.name} could not run: {exc}.")


def _check_new_places(db: Session, row: Connection, connectors, moving) -> None:
    # Where the moved pipelines will read and write, under the rules create checks: never a
    # table another pipeline writes in that database, never the table a pipeline reads.
    if any("destination" in ends for _, ends in moving):
        lock_database(db, connectors["destination"], row)
    for p, ends in moving:
        if "destination" in ends:
            dst = connectors["destination"]
            namespace, table = effective_target(dst, row.config, p.target_config, p.stream)
            try:
                # Before the collision check: Postgres cuts a longer name at 63 bytes, onto
                # whatever table shares its start.
                check_name_lengths(dst, namespace, table)
                check_target_table(dst, table)
            except PipelineConfigError as exc:
                raise HTTPException(status_code=409, detail=f"After this change {p.name} could not run: {exc}")
            others = others_writing(db, dst, row, namespace, table, exclude_id=p.id)
            if others:
                raise HTTPException(
                    status_code=409,
                    detail=f"After this change {p.name} would write {target_label(namespace, table)}, "
                    f"which is already written by: {', '.join(others)}.",
                )
        src_row = row if p.source_config_id == row.id else cast(Connection, db.get(Connection, p.source_config_id))
        dst_row = (
            row if p.destination_config_id == row.id else cast(Connection, db.get(Connection, p.destination_config_id))
        )
        src = connectors["source"] if src_row is row else _connector_for("source", src_row.connector)
        dst = connectors["destination"] if dst_row is row else _connector_for("destination", dst_row.connector)
        try:
            assert_not_its_source(src, src_row, dst, dst_row, p.read_config, p.target_config, p.stream)
        except HTTPException:
            place = target_label(*effective_target(dst, dst_row.config, p.target_config, p.stream))
            raise HTTPException(
                status_code=409, detail=f"After this change {p.name} would write {place}, the table it reads."
            )


class _KeptSecrets:
    # Secrets read before they were deleted, then whatever `rest` resolves.
    def __init__(self, kept: dict[str, str], rest: SecretResolver) -> None:
        self._kept = kept
        self._rest = rest

    def resolve(self, key: str, tenant_id: uuid.UUID) -> str:
        return self._kept[key] if key in self._kept else self._rest.resolve(key, tenant_id)


@dataclasses.dataclass
class _OldServer:
    source: BaseSource
    config: dict
    cloud_credential_id: uuid.UUID | None
    tenant_id: uuid.UUID
    secrets: _KeptSecrets
    # The moved pipelines' slots, and the CDC ones', which a failure is reported for.
    hexes: list[str]
    cdc: list[str]


def _old_slots(db: Session, fernet: Keys, row: Connection, slots_left, restarted) -> _OldServer | None:
    # The pipelines whose source moves to another database may keep a replication slot on the
    # old one, holding its WAL, which no cleanup on the new one reaches.
    hexes = [pid.hex for pid in slots_left]
    if not hexes:
        return None
    cdc = [uuid.UUID(p["id"]).hex for p in restarted if p["drops_slot"]]
    # Only what the commit deletes is read here, from our own database. A secret store and a cloud's
    # sign-in answer over the network, for as long as they like, and this transaction holds the
    # connection and its pipelines: those wait for _drop_old_slots.
    resolver = db_then_env_resolver(db, fernet)
    kept = {}
    for ref in _secret_refs(row.config):
        try:
            kept[ref.hex] = resolver.resolve(ref.hex, row.tenant_id)
        except PipelineConfigError:
            pass  # met again there, and reported
    return _OldServer(
        source=_connector_for("source", row.connector),
        config=dict(row.config),
        cloud_credential_id=row.cloud_credential_id,
        tenant_id=row.tenant_id,
        secrets=_KeptSecrets(kept, resolver),
        hexes=hexes,
        cdc=cdc,
    )


def _drop_old_slots(db: Session, old: _OldServer | None) -> list[str]:
    # As a pipeline delete does, with the moved pipelines' slots, which nothing reads there now.
    # Best effort: the old server may be gone.
    if old is None:
        return []
    src = old.source
    try:
        resolved = resolve_connection(
            old.config, old.cloud_credential_id, old.secrets, db, connector=src, tenant_id=old.tenant_id
        )
        src.connect(resolved)
        left = src.drop_slots(unused_slots(db, also=old.hexes))
    except Exception as exc:
        left = dict.fromkeys(old.cdc, str(exc))
    finally:
        close_quietly(src)
    # A pipeline no longer CDC may have no slot left to drop: only the CDC ones are reported.
    by_reason: dict[str, list[str]] = {}
    for h in old.cdc:
        if h in left:
            by_reason.setdefault(left[h], []).append(f"dr_slot_{h}")
    return [
        f"The replication slots {', '.join(slots)} on the old server could not be dropped ({reason}). "
        "Drop them there with pg_drop_replication_slot, or they keep holding its WAL."
        for reason, slots in by_reason.items()
    ]


def pipelines_using(db: Session, tenant_id: uuid.UUID, conn_id: uuid.UUID | None = None) -> dict[str, list[dict]]:
    # The pipelines that read or write through each connection, by connection id, in one query:
    # never one per connection for a list.
    query = select(Pipeline.id, Pipeline.name, Pipeline.source_config_id, Pipeline.destination_config_id).where(
        Pipeline.tenant_id == tenant_id
    )
    if conn_id is not None:
        query = query.where(or_(Pipeline.source_config_id == conn_id, Pipeline.destination_config_id == conn_id))
    using: dict[str, list[dict]] = {}
    for pid, name, source_id, destination_id in db.execute(query.order_by(Pipeline.name, Pipeline.id)):
        for end in {source_id, destination_id}:
            using.setdefault(str(end), []).append({"id": str(pid), "name": name})
    return using


def _pipelines_using(db: Session, role: str, conn_id: uuid.UUID) -> list[str]:
    column = Pipeline.source_config_id if role == "source" else Pipeline.destination_config_id
    return list(db.scalars(select(Pipeline.name).where(column == conn_id)))


def _refuse_sql_steps(db: Session, row: Connection, otherwise: str) -> None:
    # A job's SQL step (#431) runs on the connection it names, as a destination.
    in_jobs = jobs.sql_steps_on(db, row.id)
    if in_jobs:
        raise HTTPException(
            status_code=409,
            detail=f"SQL steps of these jobs run on it: {', '.join(in_jobs)}. Change or delete them first, {otherwise}.",
        )


def delete_connection(db: Session, actor: Principal, conn_id: uuid.UUID) -> None:
    # Pipelines reference connections by foreign key, so a delete would otherwise surface
    # as a raw 500 from the database.
    # Locked, and before any key: connection, then keys, the order a save takes them.
    tenant_id = actor.tenant_id
    row = _find_row(db, tenant_id, conn_id, lock=True)
    # Again, on the row as locked, as an edit checks it.
    require_use(db, actor, conn_id)
    in_use = {name for role in row.roles for name in _pipelines_using(db, role, row.id)}
    if in_use:
        raise HTTPException(
            status_code=409,
            detail=f"Used by pipelines: {', '.join(sorted(in_use))}. Delete them first.",
        )
    _refuse_sql_steps(db, row, "then delete it")
    refs = _secret_refs(row.config)
    with conflict(db, "A pipeline now uses this connection; it was not deleted."):
        # No key goes on listing it: a list grows by what its key makes (_keep_for_its_key).
        # Each key read afresh under its lock, as a save that adds to its list reads it: two
        # writers of one list would otherwise each put back what the other took out or added.
        listed = str(row.id)
        keys = select(ApiKey).where(ApiKey.tenant_id == tenant_id).order_by(ApiKey.id).with_for_update()
        for key in db.scalars(keys.execution_options(populate_existing=True)):
            held = key.connection_ids or []
            if listed in held:
                key.connection_ids = [c for c in held if c != listed]
        db.delete(row)
        _drop_unreferenced_secrets(db, tenant_id, refs)
        db.commit()


def test_connection(db: Session, fernet: Keys, tenant_id: uuid.UUID, conn_id: uuid.UUID) -> dict:
    # The saved connection's check (#288): the same as before it was saved, so the two never
    # disagree. A connection that is both is checked as each: a destination may connect where a
    # source may not (FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION). `ok` and `error` (the first thing
    # that failed) are what it always answered.
    info = get_connection(db, tenant_id, conn_id)
    connectors = _connectors_for(info["connector"], info["roles"])
    both = len(connectors) > 1
    resolved = {}
    for role, connector in connectors.items():
        try:
            resolved[role] = resolve_stored(
                db, fernet, info["config"], _credential_id(info), connector=connector, tenant_id=tenant_id
            )
        except Exception as exc:
            db.rollback()
            return {"ok": False, "error": f"As a {role}: {exc}" if both else str(exc), "checks": [_refused(role, exc)]}
    db.rollback()
    out = _run_checks(connectors, resolved)
    failed = next((c for c in out["checks"] if c["outcome"] == FAILED), None)
    error = None
    if failed is not None:
        said = failed["detail"] if failed["check"] == "Connects" else f"{failed['check']}: {failed['detail']}"
        error = f"As a {failed['role']}: {said}" if both else said
    return {**out, "error": error}


def _credential_id(info: dict):
    credential = info["cloud_credential"]
    return uuid.UUID(credential["id"]) if credential else None


def _connect(
    db: Session,
    fernet: Keys,
    tenant_id: uuid.UUID,
    info,
    role: str,
    namespace: str | None = None,
    namespaces_only=False,
    read_options=None,
    **settings,
):
    # read_options: a pipeline's, checked here against what the connector declares it takes.
    if read_options is not None:
        declared = _connector_for(role, info["connector"])
        try:
            settings["read_options"] = checked_read_options(declared, {"options": read_options})
        except PipelineConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    connector = _connector_for(role, info["connector"], **settings)
    resolved = resolve_stored(
        db, fernet, info["config"], _credential_id(info), connector=connector, tenant_id=tenant_id
    )
    try:
        resolved = apply_namespace(connector, resolved, namespace)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if namespaces_only and role == "destination":
        connector.connect_for_namespaces(resolved)
    else:
        connector.connect(resolved)
    return connector


def _connected_source(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, info, namespace: str | None = None, read_options=None, **settings
):
    if "source" not in info["roles"]:
        raise HTTPException(status_code=400, detail="Only source connections support this")
    return _connect(db, fernet, tenant_id, info, "source", namespace, read_options=read_options, **settings)


@contextmanager
def _reaching(connect, could_not, *, config_errors_whole: bool = False):
    # A connector connected for the block and closed after it, whatever happens in it. What the
    # connecting or the block raises is a 400 in the caller's words. connect: makes and connects
    # it. could_not: what could not be done, or a function of the connector (None when it never
    # connected) that says so. config_errors_whole: a PipelineConfigError is the answer as it is.
    connector = None
    try:
        connector = connect()
        yield connector
    except HTTPException:
        raise
    except Exception as exc:
        if config_errors_whole and isinstance(exc, PipelineConfigError):
            raise HTTPException(status_code=400, detail=str(exc))
        said = could_not(connector) if callable(could_not) else could_not
        raise HTTPException(status_code=400, detail=f"{said}: {exc}")
    finally:
        close_quietly(connector)


def _role_for(info, role: str | None) -> str:
    # Which of a connection's roles a request means: its own, when it has one.
    if role is None:
        if len(info["roles"]) > 1:
            raise HTTPException(
                status_code=400,
                detail="The connection is both a source and a destination: say which (role)",
            )
        return info["roles"][0]
    if role not in info["roles"]:
        raise HTTPException(status_code=400, detail=f"The connection is not a {role}")
    return role


def _streams_with_pipelines(
    db: Session, tenant_id: uuid.UUID, conn_id: uuid.UUID, info, src, namespace: str | None
) -> dict:
    wanted = effective_namespace(src, info["config"], namespace)
    key = getattr(src, "namespace_key", None)
    taken: dict[str, dict[str, str]] = {}
    rows = db.execute(
        select(Pipeline.id, Pipeline.name, Pipeline.stream, Pipeline.read_config)
        .where(Pipeline.tenant_id == tenant_id, Pipeline.source_config_id == conn_id)
        .order_by(Pipeline.name)
    )
    for pid, name, stream, read_config in rows:
        mine = effective_namespace(src, info["config"], (read_config or {}).get("namespace"))
        if key is not None and mine != wanted:
            continue
        taken.setdefault(stream, {"id": str(pid), "name": name})
    return taken


def list_namespaces_for(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, conn_id: uuid.UUID, role: str | None = None
) -> list[str]:
    info = get_connection(db, tenant_id, conn_id)
    role = _role_for(info, role)
    with _reaching(
        lambda: _connect(db, fernet, tenant_id, info, role, namespaces_only=True),
        lambda src: f"Could not list {_noun(src)}",
    ) as src:
        return src.list_namespaces()


def create_namespace_for(db: Session, fernet: Keys, tenant_id: uuid.UUID, conn_id: uuid.UUID, name: str) -> list[str]:
    info = get_connection(db, tenant_id, conn_id)
    if "destination" not in info["roles"]:
        raise HTTPException(status_code=400, detail="Only destination connections can create a namespace")
    with _reaching(
        lambda: _connect(db, fernet, tenant_id, info, "destination", namespaces_only=True),
        lambda dst: f"Could not create {_noun(dst)[:-1]} '{name}'",
        config_errors_whole=True,
    ) as dst:
        if not dst.namespace_creatable:
            raise HTTPException(status_code=400, detail=f"{dst.name} cannot create a namespace")
        dst.create_namespace(name)
        return dst.list_namespaces()


def list_targets_for(db: Session, tenant_id: uuid.UUID, conn_id: uuid.UUID) -> list[dict]:
    # What the pipelines on a destination's database write, so the wizard never re-derives that
    # rule: it only asks.
    row = _find_row(db, tenant_id, conn_id)
    if "destination" not in row.roles:
        raise HTTPException(status_code=400, detail="Only destination connections have targets")
    dst = _connector_for("destination", row.connector)
    return [
        {"namespace": namespace, "table": table, "pipeline": {"id": str(pid), "name": name}}
        for pid, name, _, namespace, table in targets_on(db, dst, row)
    ]


def describe_destination_table(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, conn_id: uuid.UUID, namespace: str | None, table: str
) -> dict:
    # The Catalog (#214, #449): one table a pipeline writes, metadata only, read through a
    # connection that can't write (connect_for_namespaces). Only a pipeline's target: which tables
    # those are is the control plane's answer (targets_on), never a guess from a table's columns.
    row = _find_row(db, tenant_id, conn_id)
    if "destination" not in row.roles:
        raise HTTPException(status_code=400, detail="Only destination connections have a catalog")
    dst_cls = _connector_for("destination", row.connector)
    # Only a pipeline writing this very database: targets_on groups connections whose database's
    # name differs only in case, which can be two databases (review of #453).
    here = database_of(dst_cls, row.config, exact=True)
    matched = next(
        (
            ({"id": str(pid), "name": name}, ns, tbl)
            for pid, name, conn, ns, tbl in targets_on(db, dst_cls, row)
            if database_of(dst_cls, conn.config, exact=True) == here
            and same_name(dst_cls, ns, namespace)
            and same_name(dst_cls, tbl, table)
        ),
        None,
    )
    if matched is None:
        raise HTTPException(status_code=404, detail=f"No pipeline writes {table} in {namespace}")
    # The names the pipeline writes, never the ones asked for: matched as its database compares
    # them, they could name another table in a database that tells case apart (SQL Server's
    # collation is the database's).
    pipeline, target_ns, target_table = matched
    namespace, table = target_ns if target_ns is not None else namespace, target_table
    info = get_connection(db, tenant_id, conn_id)
    with _reaching(
        lambda: _connect(db, fernet, tenant_id, info, "destination", namespaces_only=True),
        "Could not read the destination",
        config_errors_whole=True,
    ) as dst:
        found = dst.describe_table(namespace, table)
    return {
        "namespace": namespace,
        "name": table,
        # False until the pipeline's first run makes the table.
        "exists": found is not None,
        "columns": [{"name": c.name, "type": c.type, "nullable": c.nullable} for c in found.columns] if found else [],
        "key": found.key if found else [],
        "rows": found.rows if found else None,
        "bytes": found.bytes if found else None,
        "pipeline": pipeline,
    }


def _noun(src) -> str:
    label = getattr(src, "namespace_label", "") if src is not None else ""
    return f"{label.lower()}s" if label else "namespaces"


def list_streams_for(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, conn_id: uuid.UUID, namespace: str | None = None
) -> dict:
    info = get_connection(db, tenant_id, conn_id)
    with _reaching(lambda: _connected_source(db, fernet, tenant_id, info, namespace), "Could not list streams") as src:
        return {
            "streams": src.list_streams(),
            "pipelines": _streams_with_pipelines(db, tenant_id, conn_id, info, src, namespace),
        }


def list_stream_folders_for(
    db: Session,
    fernet: Keys,
    tenant_id: uuid.UUID,
    conn_id: uuid.UUID,
    namespace: str | None = None,
    under="",
    search="",
) -> dict:
    info = get_connection(db, tenant_id, conn_id)
    # Asked of the connector before anything connects: an unreachable database answered "could
    # not resolve host" where this was the answer, after its secrets were resolved (#270).
    if "source" in info["roles"] and not _connector_for("source", info["connector"]).browsable_streams:
        raise HTTPException(status_code=400, detail="This connection lists its tables whole")
    with _reaching(lambda: _connected_source(db, fernet, tenant_id, info, namespace), "Could not list folders") as src:
        level = src.list_stream_level(under, search)
        return {
            **dataclasses.asdict(level),
            "pipelines": _streams_with_pipelines(db, tenant_id, conn_id, info, src, namespace),
        }


def get_stream_schema(
    db: Session,
    fernet: Keys,
    tenant_id: uuid.UUID,
    conn_id: uuid.UUID,
    stream: str,
    namespace: str | None = None,
    options=None,
    pipeline_id: uuid.UUID | None = None,
) -> dict:
    # options: the read settings a pipeline would give the source, as JSON text from the query.
    # pipeline_id: the pipeline being edited, whose last run saved the columns it found (a folder
    # read from the change feed); without one the wizard is setting a pipeline up, and a source
    # may answer from a sample.
    info = get_connection(db, tenant_id, conn_id)
    saved = _saved_discovery(db, tenant_id, conn_id, stream, pipeline_id) if pipeline_id else None
    read_options = None
    if options is not None:
        try:
            read_options = json.loads(options)
        except ValueError:
            raise HTTPException(status_code=400, detail="options must be a JSON object")
    with _reaching(
        lambda: _connected_source(
            db,
            fernet,
            tenant_id,
            info,
            namespace,
            read_options,
            discovery_mode=DiscoveryMode.SAVED if pipeline_id else DiscoveryMode.SAMPLE,
            discovery_position=saved,
        ),
        "Could not read schema",
    ) as src:
        schema = src.discover(stream)
        keys = declared_keys(src, schema, stream) if src.declares_keys else None
    return {
        "stream": schema.stream,
        "columns": schema.columns,
        "not_null": sorted(schema.not_null),
        "primary_key": schema.primary_key,
        "unique_keys": (
            [{"columns": key, "primary": key == schema.primary_key} for key in keys or []]
            if src.declares_keys
            else None
        ),
        "view": src.declares_keys and keys is None,
        "cursor_columns": schema.cursor_columns,
        "read_options": schema.read_options,
        "sampled": schema.sampled,
        "cdc": schema.cdc,
    }


def _saved_discovery(
    db: Session, tenant_id: uuid.UUID, conn_id: uuid.UUID, stream: str, pipeline_id: uuid.UUID
) -> dict | None:
    # The discovery position of the pipeline's latest checkpoint, as executor._load_checkpoint
    # finds it; the pipeline must be this tenant's and read this stream of this connection.
    pipeline = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.tenant_id == tenant_id))
    if pipeline is None or pipeline.source_config_id != conn_id or pipeline.stream != stream:
        raise HTTPException(status_code=400, detail="That pipeline doesn't read this stream")
    checkpoint = db.scalar(latest_checkpoint(pipeline_id, pipeline.moved_at))
    return (checkpoint or {}).get("discovery")
