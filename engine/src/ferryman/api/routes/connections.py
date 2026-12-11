import uuid
from dataclasses import replace

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from ferryman.api import audit, cloud_credentials, secret_stores
from ferryman.api import connection_access as access
from ferryman.api import connections as svc
from ferryman.api.deps import get_fernet, get_session, require
from ferryman.api.principal import API_KEY, Principal
from ferryman.api.schemas import (
    AccessTeamOut,
    ConnectionCheck,
    ConnectionCheckOut,
    ConnectionCreate,
    ConnectionCredentialOut,
    ConnectionOut,
    ConnectionRole,
    ConnectionSecretStoreOut,
    ConnectionTestOut,
    ConnectionUpdate,
    ConnectionUpdatedOut,
    DestinationTableInfoOut,
    NamespaceCreate,
    NamespacesOut,
    StreamFoldersOut,
    StreamSchemaOut,
    StreamsOut,
    TargetsOut,
)
from ferryman.secrets import Keys

router = APIRouter()


def _out(actor: Principal, db: Session, connection: dict, using: dict | None = None) -> dict:
    usable = access.can_use(actor, connection["id"], connection["access_teams"])
    if "pipelines:view" not in actor.permissions:
        return {**connection, "usable": usable, "pipelines": None}
    if using is None:
        using = svc.pipelines_using(db, actor.tenant_id, uuid.UUID(connection["id"]))
    return {**connection, "usable": usable, "pipelines": using.get(connection["id"], [])}


def _with_its_own(actor: Principal, connection: dict):
    # The key as the save left it (connections._keep_for_its_key): the principal was read before,
    # and the answer says whether the caller may use what it just made or restricted.
    if actor.kind != API_KEY or connection["access_teams"] is None:
        return actor
    return replace(actor, connection_ids=actor.connection_ids | {connection["id"]})


@router.post("/connections", response_model=ConnectionOut, status_code=201)
def create(
    body: ConnectionCreate,
    actor: Principal = Depends(require("connections:create")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    out = svc.create_connection(db, fernet, actor, body)
    audit.record(db, actor, "connection.create", "connection", out["id"], out["name"])
    return _out(_with_its_own(actor, out), db, out)


@router.get("/connections", response_model=list[ConnectionOut])
def list_connections(actor: Principal = Depends(require("connections:view")), db: Session = Depends(get_session)):
    using = svc.pipelines_using(db, actor.tenant_id) if "pipelines:view" in actor.permissions else None
    return [_out(actor, db, c, using) for c in svc.list_connections(db, actor.tenant_id)]


# Before /connections/{conn_id}, which would read "access-teams" as an id.
@router.get("/connections/access-teams", response_model=list[AccessTeamOut])
def access_teams(actor: Principal = Depends(require("connections:view")), db: Session = Depends(get_session)):
    return access.team_options(db, actor.tenant_id)


# The cloud credentials the caller may give a connection, for its sign-in choice. Before
# /connections/{conn_id} too.
@router.get("/connections/cloud-credentials", response_model=list[ConnectionCredentialOut])
def usable_cloud_credentials(
    actor: Principal = Depends(require("connections:view")), db: Session = Depends(get_session)
):
    return [
        {"id": str(c.id), "name": c.name, "provider": c.provider}
        for c in cloud_credentials.usable_credentials(db, actor)
    ]


# The secret stores whose secrets the caller may name on a connection, with the names each gives
# out. Before /connections/{conn_id} too.
@router.get("/connections/secret-stores", response_model=list[ConnectionSecretStoreOut])
def usable_secret_stores(actor: Principal = Depends(require("connections:view")), db: Session = Depends(get_session)):
    return [
        {"id": str(s.id), "name": s.name, "type": s.type, "allowed_names": s.allowed_names}
        for s in secret_stores.usable_stores(db, actor)
    ]


@router.get("/connections/{conn_id}", response_model=ConnectionOut)
def get_connection(
    conn_id: uuid.UUID, actor: Principal = Depends(require("connections:view")), db: Session = Depends(get_session)
):
    return _out(actor, db, svc.get_connection(db, actor.tenant_id, conn_id))


@router.patch("/connections/{conn_id}", response_model=ConnectionUpdatedOut)
def update_connection(
    conn_id: uuid.UUID,
    body: ConnectionUpdate,
    dry_run: bool = False,
    actor: Principal = Depends(require("connections:update")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, conn_id)
    out = svc.update_connection(db, fernet, actor, conn_id, body, dry_run=dry_run)
    # It passed the access check above, and an edit that restricts it keeps that for its key.
    actor = _with_its_own(actor, out)
    if dry_run:
        return _out(actor, db, out)
    changed = audit.changed_fields(body)
    # The confirmation names pipelines, not a setting of the connection.
    changed["fields"] = [f for f in changed["fields"] if f != "confirmed_restarts"]
    audit.record(db, actor, "connection.update", "connection", out["id"], out["name"], changed)
    for p in out["restarted"]:
        detail = {
            "from": "start",
            "because": "connection.update",
            "connection_id": out["id"],
            "connection_name": out["name"],
        }
        audit.record(db, actor, "pipeline.restart", "pipeline", p["id"], p["name"], detail)
    return _out(actor, db, out)


@router.delete("/connections/{conn_id}", status_code=204)
def delete_connection(
    conn_id: uuid.UUID, actor: Principal = Depends(require("connections:delete")), db: Session = Depends(get_session)
):
    access.require_use(db, actor, conn_id)
    before = svc.get_connection(db, actor.tenant_id, conn_id)
    svc.delete_connection(db, actor.tenant_id, conn_id)
    audit.record(db, actor, "connection.delete", "connection", conn_id, before["name"])
    return Response(status_code=204)


# Before /connections/{conn_id}'s own routes, and saving nothing: no audit event.
@router.post("/connections/check", response_model=ConnectionCheckOut)
def check_connection(
    body: ConnectionCheck,
    request: Request,
    actor: Principal = Depends(require("connections:view")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    # The check a save is made behind (#288), for whoever may make that save: creating for a new
    # connection, editing (and the connection's own access) for one that exists. Not
    # connections:test: this is part of saving. Creating gives no right to an existing
    # connection's stored secret, which an edit's check connects with.
    needed = "connections:create" if body.connection_id is None else "connections:update"
    if needed not in actor.permissions:
        raise HTTPException(status_code=403, detail=f"Missing permission: {needed}")
    if body.connection_id is not None:
        access.require_use(db, actor, body.connection_id)
    # It connects to a host the caller just typed: a bounded number a minute, counted first.
    wait = request.app.state.check_rate_limit.take((actor.kind, actor.id))
    if wait is not None:
        raise HTTPException(
            status_code=429,
            detail=f"Too many connection checks: try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )
    return svc.check_connection(db, fernet, actor, body)


def _set_status(action: str):
    # Pause, resume, disable and enable: the connection's own state (#484). Whoever may edit it,
    # under the access check of any other edit; using it, or operating its pipelines, is not enough.
    def route(
        conn_id: uuid.UUID,
        actor: Principal = Depends(require("connections:update")),
        db: Session = Depends(get_session),
    ):
        access.require_use(db, actor, conn_id)
        out = svc.set_status(db, actor, conn_id, action)
        audit.record(db, actor, f"connection.{action}", "connection", out["id"], out["name"])
        return _out(actor, db, out)

    route.__name__ = f"{action}_connection"
    return route


for _action in ("pause", "resume", "disable", "enable"):
    router.post(f"/connections/{{conn_id}}/{_action}", response_model=ConnectionOut)(_set_status(_action))


@router.post("/connections/{conn_id}/test", response_model=ConnectionTestOut)
def test_connection(
    conn_id: uuid.UUID,
    actor: Principal = Depends(require("connections:test")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, conn_id)
    return svc.test_connection(db, fernet, actor.tenant_id, conn_id)


@router.get("/connections/{conn_id}/streams", response_model=StreamsOut)
def streams(
    conn_id: uuid.UUID,
    namespace: str | None = Query(default=None, max_length=255),
    actor: Principal = Depends(require("connections:use")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, conn_id)
    return svc.list_streams_for(db, fernet, actor.tenant_id, conn_id, namespace)


# One level of a source whose streams are folders (Blob Storage): the folders under `under` whose
# names start with `search`.
@router.get("/connections/{conn_id}/stream-folders", response_model=StreamFoldersOut)
def stream_folders(
    conn_id: uuid.UUID,
    namespace: str | None = Query(default=None, max_length=255),
    under: str = Query(default="", max_length=1024),
    search: str = Query(default="", max_length=1024),
    actor: Principal = Depends(require("connections:use")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, conn_id)
    return svc.list_stream_folders_for(db, fernet, actor.tenant_id, conn_id, namespace, under, search)


# role: which side's namespaces, for a connection that is both; a destination lists them without
# its write guards (connect_for_namespaces).
@router.get("/connections/{conn_id}/namespaces", response_model=NamespacesOut)
def namespaces(
    conn_id: uuid.UUID,
    role: ConnectionRole | None = None,
    actor: Principal = Depends(require("connections:use")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, conn_id)
    return {"namespaces": svc.list_namespaces_for(db, fernet, actor.tenant_id, conn_id, role)}


@router.get("/connections/{conn_id}/targets", response_model=TargetsOut)
def targets(
    conn_id: uuid.UUID,
    actor: Principal = Depends(require("connections:use", "pipelines:view")),
    db: Session = Depends(get_session),
):
    return {"targets": svc.list_targets_for(db, actor.tenant_id, conn_id)}


# The Catalog (#214, #449): one table a pipeline writes, metadata only, through the connection's
# credentials, so it is gated as the other lookups are, and as /targets, the Catalog's listing.
@router.get("/connections/{conn_id}/table", response_model=DestinationTableInfoOut)
def destination_table(
    conn_id: uuid.UUID,
    namespace: str = Query(max_length=255),
    name: str = Query(max_length=1024),
    actor: Principal = Depends(require("connections:use", "pipelines:view")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, conn_id)
    return svc.describe_destination_table(db, fernet, actor.tenant_id, conn_id, namespace, name)


@router.post("/connections/{conn_id}/namespaces", response_model=NamespacesOut, status_code=201)
def create_namespace(
    conn_id: uuid.UUID,
    payload: NamespaceCreate,
    actor: Principal = Depends(require("connections:use", "pipelines:create")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, conn_id)
    namespaces = svc.create_namespace_for(db, fernet, actor.tenant_id, conn_id, payload.name)
    name = audit.name_of(db, actor.tenant_id, "connection", conn_id)
    audit.record(db, actor, "connection.create_namespace", "connection", conn_id, name, {"namespace": payload.name})
    return {"namespaces": namespaces}


@router.get("/connections/{conn_id}/streams/{stream:path}/schema", response_model=StreamSchemaOut)
def stream_schema(
    conn_id: uuid.UUID,
    stream: str,
    namespace: str | None = Query(default=None, max_length=255),
    options: str | None = Query(default=None, max_length=4096),
    pipeline_id: uuid.UUID | None = None,
    actor: Principal = Depends(require("connections:use")),
    db: Session = Depends(get_session),
    fernet: Keys = Depends(get_fernet),
):
    access.require_use(db, actor, conn_id)
    return svc.get_stream_schema(db, fernet, actor.tenant_id, conn_id, stream, namespace, options, pipeline_id)
