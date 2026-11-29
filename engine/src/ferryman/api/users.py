import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ferryman.api import roles, teams
from ferryman.api.principal import team_ids_of
from ferryman.api.security import hash_password
from ferryman.db.models.user import User
from ferryman.enums import UserRole


def _serialize(db, u: User) -> dict:
    return {
        "id": u.id,
        "email": u.email,
        "tenant_id": u.tenant_id,
        "role": str(u.role),
        "role_name": roles.role_name(db, u),
    }


def _get_in_tenant(session, tenant_id, user_id) -> User:
    row = session.get(User, user_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="User not found")
    return row


def _not_more_powerful(session, actor: User, target: User) -> None:
    # Resetting an administrator's password is taking the account: a user may only act on
    # someone whose role allows no more than their own.
    if not roles.permissions_of(session, target) <= roles.permissions_of(session, actor):
        raise HTTPException(status_code=403, detail="You can't change a user whose role allows more than yours")
    # A team is a grant of every connection and cloud credential restricted to it, which no
    # permission shows: taking over an account in one would use credentials the actor was
    # refused. Admin is in every team's list, so an Admin's account is beyond anyone else's.
    if actor.role == UserRole.ADMIN.value:
        return
    if target.role == UserRole.ADMIN.value:
        raise HTTPException(status_code=403, detail="Only an Admin can change an Admin")
    if not team_ids_of(session, target.id, target.tenant_id) <= team_ids_of(session, actor.id, actor.tenant_id):
        raise HTTPException(status_code=403, detail="You can't change a user who is in a team you are not in")


def list_users(session, tenant_id) -> list[dict]:
    rows = session.scalars(select(User).where(User.tenant_id == tenant_id).order_by(User.email))
    return [_serialize(session, u) for u in rows]


def create_user(session, actor: User, payload) -> dict:
    roles.role_for_grant(session, actor, payload.role)
    row = User(
        id=uuid.uuid4(),
        tenant_id=actor.tenant_id,
        email=payload.email,
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="A user with this email already exists")
    session.refresh(row)
    return _serialize(session, row)


def get_user(session, tenant_id, user_id) -> dict:
    return _serialize(session, _get_in_tenant(session, tenant_id, user_id))


def reset_password(session, actor: User, user_id, payload) -> dict:
    row = _get_in_tenant(session, actor.tenant_id, user_id)
    # A reset asks for no current password: one's own goes through PUT /me/password, which does.
    if row.id == actor.id:
        raise HTTPException(
            status_code=409, detail="Change your own password with Change password, which asks for the current one"
        )
    _not_more_powerful(session, actor, row)
    row.password_hash = hash_password(payload.password)
    # A reset must also lock out whoever held the old one: counted up in the database, so a
    # password change committed meanwhile can't land on the same version and keep its session.
    row.session_version = User.session_version + 1
    session.commit()
    session.refresh(row)
    return _serialize(session, row)


def set_role(session, actor: User, user_id, payload) -> dict:
    row = _get_in_tenant(session, actor.tenant_id, user_id)
    # Demoting yourself is the easy way to leave a tenant with nobody who can administer it.
    # With the self-delete guard and the not-more-powerful rule this makes a separate "last
    # admin" check unnecessary: whoever acts holds everything the target holds and is not the
    # target, so someone with that power remains.
    if row.id == actor.id:
        raise HTTPException(status_code=409, detail="You cannot change your own role")
    _not_more_powerful(session, actor, row)
    roles.role_for_grant(session, actor, payload.role)
    row.role = payload.role
    session.commit()
    session.refresh(row)
    return _serialize(session, row)


def delete_user(session, tenant_id, user_id, actor: User) -> None:
    # Locked first: a team taking this user in holds the same lock (teams._member_ids), so
    # by the time it is ours that team's row is there for leave_all to remove.
    row = session.get(User, user_id, with_for_update=True, populate_existing=True)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="User not found")
    if row.id == actor.id:
        raise HTTPException(status_code=409, detail="You cannot delete yourself")
    _not_more_powerful(session, actor, row)
    teams.leave_all(session, tenant_id, row.id)
    session.delete(row)
    session.commit()
