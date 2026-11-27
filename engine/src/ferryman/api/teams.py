import uuid

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from ferryman.api.principal import Principal
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.connection import Connection
from ferryman.db.models.membership import Membership
from ferryman.db.models.team import Team, TeamMember
from ferryman.db.models.user import User
from ferryman.enums import UserRole


def _members(db, team_ids) -> dict[uuid.UUID, list[dict]]:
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


def list_teams(db, tenant_id) -> list[dict]:
    rows = list(db.scalars(select(Team).where(Team.tenant_id == tenant_id).order_by(Team.name)))
    members = _members(db, [r.id for r in rows])
    return [_serialize(r, members[r.id]) for r in rows]


def _row(db, tenant_id, team_id: uuid.UUID, *, lock: bool = False) -> Team:
    # lock: for a change to its members, so two at once can't each add to what the other read
    # and leave a list neither asked for.
    row = db.get(Team, team_id, with_for_update=lock, populate_existing=lock)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Team not found")
    return row


def get_team(db, tenant_id, team_id: uuid.UUID) -> dict:
    row = _row(db, tenant_id, team_id)
    return _serialize(row, _members(db, [row.id])[row.id])


def _clean_name(db, tenant_id, name: str, ignore: uuid.UUID | None = None) -> str:
    # One name whatever its capitals, as a role's is: two teams told apart by a capital are one
    # team to whoever ticks a box.
    others = db.execute(select(Team.id, Team.name).where(Team.tenant_id == tenant_id))
    if any(n.lower() == name.lower() and i != ignore for i, n in others):
        raise HTTPException(status_code=409, detail=f"A team named {name} already exists")
    return name


def _member_ids(db, tenant_id, member_ids) -> set[uuid.UUID]:
    # Only the organization's own users: an id from another organization is unknown here. Their
    # memberships are locked until the commit, so removing one from the organization waits and
    # then takes them out of this team too (users.delete_user), never leaving a member behind.
    wanted = set(member_ids)
    known = set(
        db.scalars(
            select(Membership.user_id)
            .where(Membership.tenant_id == tenant_id, Membership.user_id.in_(wanted))
            .with_for_update()
        )
    )
    if wanted - known:
        raise HTTPException(status_code=400, detail="Unknown users in the team's members")
    return wanted


def _commit(db, name: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A team named {name} already exists")


def create_team(db, actor: Principal, payload) -> dict:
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
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A team named {name} already exists")
    db.add_all(TeamMember(team_id=row.id, user_id=user_id) for user_id in members)
    _commit(db, name)
    return get_team(db, actor.tenant_id, row.id)


def update_team(db, actor: Principal, team_id: uuid.UUID, payload) -> tuple[dict, dict]:
    # The team as it was and as it is, both read under its lock, for the audit's added and removed.
    row = _row(db, actor.tenant_id, team_id, lock=True)
    before = _serialize(row, _members(db, [row.id])[row.id])
    patch = payload.model_dump(exclude_unset=True)
    # Nothing is written before the commit, which answers a name taken meanwhile with a 409.
    with db.no_autoflush:
        _apply(db, actor, row, patch)
    _commit(db, row.name)
    return before, get_team(db, actor.tenant_id, row.id)


def _apply(db, actor: Principal, row: Team, patch: dict) -> None:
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


def _restricted_to(db, tenant_id, key: str) -> list[str]:
    # What is restricted to the team, each named with its kind.
    out = []
    for model, kind in ((Connection, "connection"), (CloudCredential, "cloud credential")):
        rows = db.execute(
            select(model.name, model.access_teams)
            .where(model.tenant_id == tenant_id, model.access_teams.is_not(None))
            .order_by(model.name)
        )
        out += [f"{kind} {name}" for name, access in rows if key in access]
    return out


def delete_team(db, actor: Principal, team_id: uuid.UUID) -> None:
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


def leave_all(db, tenant_id, user_id) -> None:
    # Someone removed from the organization is out of its teams. Not committed here.
    teams = select(Team.id).where(Team.tenant_id == tenant_id)
    db.execute(delete(TeamMember).where(TeamMember.user_id == user_id, TeamMember.team_id.in_(teams)))
