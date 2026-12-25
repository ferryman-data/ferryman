import uuid

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.principal import Principal
from ferryman.api.schemas import TeamCreate, TeamUpdate
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.connection import Connection
from ferryman.db.models.secret_store import SecretStore
from ferryman.db.models.team import Team, TeamMember
from ferryman.db.models.user import User
from ferryman.enums import UserRole


def _members(db: Session, team_ids) -> dict[uuid.UUID, list[dict]]:
    out: dict[uuid.UUID, list[dict]] = {team_id: [] for team_id in team_ids}
    if not out:
        return out
    rows = db.execute(
        select(TeamMember.team_id, User.id, User.email)
        .join(User, User.id == TeamMember.user_id)
        .where(TeamMember.team_id.in_(out))
        .order_by(User.email)
    )
    for team_id, user_id, email in rows:
        out[team_id].append({"id": str(user_id), "email": email})
    return out


def _serialize(row: Team, members: list[dict]) -> dict:
    return {"id": str(row.id), "name": row.name, "description": row.description, "members": members}


def list_teams(db: Session, tenant_id: uuid.UUID) -> list[dict]:
    rows = list(db.scalars(select(Team).where(Team.tenant_id == tenant_id).order_by(Team.name)))
    members = _members(db, [r.id for r in rows])
    return [_serialize(r, members[r.id]) for r in rows]


def _row(db: Session, tenant_id: uuid.UUID, team_id: uuid.UUID, *, lock: bool = False) -> Team:
    # lock: for a change to its members, so two at once can't each add to what the other read
    # and leave a list neither asked for.
    return get_in_tenant(db, Team, team_id, tenant_id, "Team", lock=lock)


def get_team(db: Session, tenant_id: uuid.UUID, team_id: uuid.UUID) -> dict:
    row = _row(db, tenant_id, team_id)
    return _serialize(row, _members(db, [row.id])[row.id])


def _clean_name(db: Session, tenant_id: uuid.UUID, name: str, ignore: uuid.UUID | None = None) -> str:
    # One name whatever its capitals, as a role's is: two teams told apart by a capital are one
    # team to whoever ticks a box.
    others = db.execute(select(Team.id, Team.name).where(Team.tenant_id == tenant_id))
    if any(n.lower() == name.lower() and i != ignore for i, n in others):
        raise HTTPException(status_code=409, detail=f"A team named {name} already exists")
    return name


def _member_ids(db: Session, tenant_id: uuid.UUID, member_ids) -> set[uuid.UUID]:
    # Only the organization's own users: any other id is unknown here. Their rows are locked
    # until the commit, so deleting one waits and then takes them out of this team too
    # (users.delete_user), never leaving a member behind. In the order users._locked takes them.
    wanted = set(member_ids)
    rows = select(User.id).where(User.tenant_id == tenant_id, User.id.in_(wanted)).order_by(User.id)
    known = set(db.scalars(rows.with_for_update()))
    if wanted - known:
        raise HTTPException(status_code=400, detail="Unknown users in the team's members")
    return wanted


def _commit(db: Session, name: str) -> None:
    with conflict(db, f"A team named {name} already exists"):
        db.commit()


def create_team(db: Session, actor: Principal, payload: TeamCreate) -> dict:
    # Anyone may be put in a new team: nothing is restricted to it yet.
    name = _clean_name(db, actor.tenant_id, payload.name)
    members = _member_ids(db, actor.tenant_id, payload.member_ids)
    row = Team(
        id=uuid.uuid4(),
        tenant_id=actor.tenant_id,
        name=name,
        description=(payload.description or "").strip() or None,
    )
    db.add(row)
    with conflict(db, f"A team named {name} already exists"):
        db.flush()
    db.add_all(TeamMember(team_id=row.id, user_id=user_id) for user_id in members)
    _commit(db, name)
    return get_team(db, actor.tenant_id, row.id)


def update_team(db: Session, actor: Principal, team_id: uuid.UUID, payload: TeamUpdate) -> tuple[dict, dict]:
    # The team as it was and as it is, both read under its lock, for the audit's added and removed.
    row = _row(db, actor.tenant_id, team_id, lock=True)
    before = _serialize(row, _members(db, [row.id])[row.id])
    patch = payload.model_dump(exclude_unset=True)
    # Nothing is written before the commit, which answers a name taken meanwhile with a 409.
    with db.no_autoflush:
        _apply(db, actor, row, patch)
    _commit(db, row.name)
    return before, get_team(db, actor.tenant_id, row.id)


def _apply(db: Session, actor: Principal, row: Team, patch: dict) -> None:
    if patch.get("name") is not None:
        row.name = _clean_name(db, actor.tenant_id, patch["name"], ignore=row.id)
    if "description" in patch:
        row.description = (patch["description"] or "").strip() or None
    if patch.get("member_ids") is not None:
        wanted = _member_ids(db, actor.tenant_id, patch["member_ids"])
        current = set(db.scalars(select(TeamMember.user_id).where(TeamMember.team_id == row.id)))
        added = wanted - current
        # A member can use every connection and cloud credential restricted to the team. Adding
        # one, yourself included, hands that out, so it takes someone who already has it.
        admin = actor.user is not None and actor.user.role == UserRole.ADMIN.value
        # Asked of the members read under the team's lock, never the principal's own list, read
        # before it: someone taken out while waiting doesn't put themselves back.
        member = actor.user is not None and actor.user.id in current
        if added and not admin and not member:
            raise HTTPException(status_code=403, detail="Only an Admin or a member of the team can add members to it")
        if current - wanted:
            db.execute(delete(TeamMember).where(TeamMember.team_id == row.id, TeamMember.user_id.in_(current - wanted)))
        db.add_all(TeamMember(team_id=row.id, user_id=user_id) for user_id in added)


def _restricted_to(db: Session, tenant_id: uuid.UUID, key: str) -> list[str]:
    # What is restricted to the team, each named with its kind.
    out = []
    kinds = ((Connection, "connection"), (CloudCredential, "cloud credential"), (SecretStore, "secret store"))
    for model, kind in kinds:
        rows = db.execute(
            select(model.name, model.access_teams)
            .where(model.tenant_id == tenant_id, model.access_teams.is_not(None))
            .order_by(model.name)
        )
        out += [f"{kind} {name}" for name, access in rows if key in access]
    return out


def delete_team(db: Session, actor: Principal, team_id: uuid.UUID) -> None:
    row = _row(db, actor.tenant_id, team_id, lock=True)
    # Deleted while named there, its id would stay in the list, where no form could untick it
    # (#266), and a list left with only that id would lock out everyone but an Admin.
    restricted = _restricted_to(db, actor.tenant_id, str(row.id))
    if restricted:
        raise HTTPException(
            status_code=409,
            detail=f"Restricted to this team: {', '.join(restricted)}. Take the team off them first.",
        )
    db.execute(delete(TeamMember).where(TeamMember.team_id == row.id))
    db.delete(row)
    db.commit()


def leave_all(db: Session, tenant_id: uuid.UUID, user_id: uuid.UUID) -> None:
    # A deleted user is out of every team. Not committed here.
    teams = select(Team.id).where(Team.tenant_id == tenant_id)
    db.execute(delete(TeamMember).where(TeamMember.user_id == user_id, TeamMember.team_id.in_(teams)))
