import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ferryman.api.principal import API_KEY, Principal
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.team import Team
from ferryman.enums import UserRole


def in_a_team(actor: Principal, access_teams: list) -> bool:
    # Admin is in every list: someone must always be able to open what a team was given.
    return (actor.user is not None and actor.user.role == UserRole.ADMIN.value) or bool(
        actor.team_ids.intersection(access_teams)
    )


def can_use(actor: Principal, conn_id: uuid.UUID, access_teams: list | None) -> bool:
    # Using a connection sends its stored credentials wherever the request takes them: a test,
    # a table list, a schema created, a pipeline created, edited or run. Seeing it, and the
    # pipelines on it, doesn't, and is not gated here.
    if access_teams is None:
        return True
    if actor.kind == API_KEY:
        return str(conn_id) in actor.connection_ids
    return in_a_team(actor, access_teams)


def usable_connections(db: Session, actor: Principal, conn_ids) -> dict[str, bool]:
    ids = set(conn_ids)
    if not ids:
        return {}
    rows = db.execute(
        select(Connection.id, Connection.access_teams).where(
            Connection.tenant_id == actor.tenant_id, Connection.id.in_(ids)
        )
    )
    return {str(cid): can_use(actor, cid, access_teams) for cid, access_teams in rows}


def require_pipeline_use(db: Session, actor: Principal, pipeline_id: uuid.UUID) -> None:
    # Changing or running a pipeline acts through both its connections' credentials, so it needs
    # the use of both. An unknown pipeline is left to the service, which answers 404.
    row = db.get(Pipeline, pipeline_id)
    if row is None or row.tenant_id != actor.tenant_id:
        return
    require_use(db, actor, row.source_config_id)
    require_use(db, actor, row.destination_config_id)


def require_use(db: Session, actor: Principal, conn_id: uuid.UUID, *, referenced: bool = False) -> None:
    # referenced: an id from a request body, whose service answers an unknown one with a 400.
    row = db.get(Connection, conn_id)
    if row is not None and row.tenant_id == actor.tenant_id:
        if not can_use(actor, row.id, row.access_teams):
            raise HTTPException(status_code=403, detail=f"You don't have access to the connection '{row.name}'")
        return
    if not referenced:
        raise HTTPException(status_code=404, detail="Connection not found")


def connection_exists(db: Session, tenant_id: uuid.UUID, conn_id: uuid.UUID) -> bool:
    row = db.get(Connection, uuid.UUID(str(conn_id)))
    return row is not None and row.tenant_id == tenant_id


def team_options(db: Session, tenant_id: uuid.UUID) -> list[dict]:
    # The teams a connection can be restricted to. Admin always has access, and is not one.
    teams = db.scalars(select(Team).where(Team.tenant_id == tenant_id).order_by(Team.name))
    return [{"key": str(t.id), "name": t.name} for t in teams]


def check_access_teams(
    db: Session, tenant_id: uuid.UUID, access_teams: list | None, stored: list | None = None
) -> list | None:
    # stored: the list being replaced. A team in it that no longer exists (deleted in the moment
    # between this check and a delete's) is dropped when a form sends it back, never refused: no
    # form has a box to untick for it (#266).
    if access_teams is None:
        return None
    known = {option["key"] for option in team_options(db, tenant_id)}
    access_teams = [key for key in access_teams if key in known or key not in (stored or ())]
    unknown = [key for key in access_teams if key not in known]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown teams: {', '.join(unknown)}")
    return sorted(set(access_teams))
