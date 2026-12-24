import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ferryman.api import roles, teams
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.principal import team_ids_of
from ferryman.api.schemas import PasswordReset, RoleChange, UserCreate
from ferryman.api.security import hash_password
from ferryman.db.models.user import User
from ferryman.enums import UserRole


def _serialize(db: Session, u: User) -> dict:
    return {
        "id": u.id,
        "email": u.email,
        "tenant_id": u.tenant_id,
        "role": str(u.role),
        "role_name": roles.role_name(db, u),
    }


def _get_in_tenant(db: Session, tenant_id: uuid.UUID, user_id: uuid.UUID) -> User:
    return get_in_tenant(db, User, user_id, tenant_id, "User")


def _not_more_powerful(db: Session, actor: User, target: User) -> None:
    # Resetting an administrator's password is taking the account: a user may only act on
    # someone whose role allows no more than their own.
    if not roles.permissions_of(db, target) <= roles.permissions_of(db, actor):
        raise HTTPException(status_code=403, detail="You can't change a user whose role allows more than yours")
    # A team is a grant of every connection and cloud credential restricted to it, which no
    # permission shows: taking over an account in one would use credentials the actor was
    # refused. Admin is in every team's list, so an Admin's account is beyond anyone else's.
    if actor.role == UserRole.ADMIN.value:
        return
    if target.role == UserRole.ADMIN.value:
        raise HTTPException(status_code=403, detail="Only an Admin can change an Admin")
    if not team_ids_of(db, target.id, target.tenant_id) <= team_ids_of(db, actor.id, actor.tenant_id):
        raise HTTPException(status_code=403, detail="You can't change a user who is in a team you are not in")


def _locked(db: Session, actor: User, user_id: uuid.UUID) -> User:
    # The target, with both rows locked in one order and read again: two Admins demoting or
    # deleting each other at once each passed on the role the other was taking away, and left no
    # Admin. The one that waited here finds its own role changed, or itself gone.
    role = actor.role
    ids = [actor.id, user_id]
    in_order = select(User).where(User.tenant_id == actor.tenant_id, User.id.in_(ids)).order_by(User.id)
    found = {u.id: u for u in db.scalars(in_order.with_for_update().execution_options(populate_existing=True))}
    if ids[0] not in found or found[ids[0]].role != role:
        raise HTTPException(status_code=403, detail="Your own role was changed meanwhile")
    if user_id not in found:
        raise HTTPException(status_code=404, detail="User not found")
    return found[user_id]


def list_users(db: Session, tenant_id: uuid.UUID) -> list[dict]:
    rows = db.scalars(select(User).where(User.tenant_id == tenant_id).order_by(User.email))
    return [_serialize(db, u) for u in rows]


def create_user(db: Session, actor: User, payload: UserCreate) -> dict:
    roles.role_for_grant(db, actor, payload.role)
    row = User(
        id=uuid.uuid4(),
        tenant_id=actor.tenant_id,
        email=payload.email,
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    db.add(row)
    with conflict(db, "A user with this email already exists"):
        db.commit()
    db.refresh(row)
    return _serialize(db, row)


def get_user(db: Session, tenant_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    return _serialize(db, _get_in_tenant(db, tenant_id, user_id))


def reset_password(db: Session, actor: User, user_id: uuid.UUID, payload: PasswordReset) -> dict:
    row = _get_in_tenant(db, actor.tenant_id, user_id)
    # A reset asks for no current password: one's own goes through PUT /me/password, which does.
    if row.id == actor.id:
        raise HTTPException(
            status_code=409, detail="Change your own password with Change password, which asks for the current one"
        )
    _not_more_powerful(db, actor, row)
    row.password_hash = hash_password(payload.password)
    # A reset must also lock out whoever held the old one: counted up in the database, so a
    # password change committed meanwhile can't land on the same version and keep its session.
    row.session_version = User.session_version + 1
    db.commit()
    db.refresh(row)
    return _serialize(db, row)


def set_role(db: Session, actor: User, user_id: uuid.UUID, payload: RoleChange) -> dict:
    row = _locked(db, actor, user_id)
    # Demoting yourself is the easy way to leave a tenant with nobody who can administer it.
    # With the self-delete guard and the not-more-powerful rule this makes a separate "last
    # admin" check unnecessary: whoever acts holds everything the target holds, still does under
    # the lock, and is not the target, so someone with that power remains.
    if row.id == actor.id:
        raise HTTPException(status_code=409, detail="You cannot change your own role")
    _not_more_powerful(db, actor, row)
    roles.role_for_grant(db, actor, payload.role)
    row.role = payload.role
    db.commit()
    db.refresh(row)
    return _serialize(db, row)


def delete_user(db: Session, actor: User, user_id: uuid.UUID) -> None:
    # Locked first: a team taking this user in holds the same lock (teams._member_ids), so
    # by the time it is ours that team's row is there for leave_all to remove.
    row = _locked(db, actor, user_id)
    if row.id == actor.id:
        raise HTTPException(status_code=409, detail="You cannot delete yourself")
    _not_more_powerful(db, actor, row)
    teams.leave_all(db, actor.tenant_id, row.id)
    db.delete(row)
    db.commit()
