import uuid

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from ferryman.api import roles, teams
from ferryman.api.membership import Member, member_of, members
from ferryman.api.principal import team_ids_of
from ferryman.api.security import hash_password
from ferryman.db.models.membership import Membership
from ferryman.db.models.user import User
from ferryman.enums import UserRole


def _serialize(db, m: Member) -> dict:
    return {
        "id": m.id,
        "email": m.email,
        "tenant_id": m.tenant_id,
        "role": m.role,
        "role_name": roles.role_name(db, m),
    }


def _get_in_tenant(session, tenant_id, user_id) -> Member:
    row = session.get(User, user_id)
    found = member_of(session, row, tenant_id) if row is not None else None
    if found is None:
        raise HTTPException(status_code=404, detail="User not found")
    return found


def _not_more_powerful(session, actor: Member, target: Member) -> None:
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


def _not_more_powerful_anywhere(session, actor: Member, target: Member) -> None:
    # A password is the account's, in every organization it belongs to: resetting it from one
    # takes the account in the others too. So the rule above must hold in each of them, by the
    # roles the two have there; an organization the actor isn't in is one they hold nothing in.
    others = session.scalars(
        select(Membership).where(Membership.user_id == target.id, Membership.tenant_id != target.tenant_id)
    )
    for other in others:
        there = member_of(session, actor.user, other.tenant_id)
        if there is None:
            raise HTTPException(
                status_code=403,
                detail="This user also belongs to an organization you are not in, so you can't reset their password",
            )
        _not_more_powerful(session, there, Member(user=target.user, tenant_id=other.tenant_id, role=str(other.role)))


def list_users(session, tenant_id) -> list[dict]:
    return [_serialize(session, m) for m in members(session, tenant_id)]


def create_user(session, actor: Member, payload) -> dict:
    roles.role_for_grant(session, actor, payload.role)
    row = session.scalar(select(User).where(User.email == payload.email))
    # An account the deployment already has joins this organization as it is: its password stays
    # its owner's, and the one sent is not used.
    existing = row is not None
    if row is None:
        row = User(id=uuid.uuid4(), email=payload.email, password_hash=hash_password(payload.password))
        session.add(row)
    elif member_of(session, row, actor.tenant_id) is not None:
        raise HTTPException(status_code=409, detail="A user with this email already exists")
    try:
        session.flush()
        session.add(Membership(user_id=row.id, tenant_id=actor.tenant_id, role=payload.role))
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="A user with this email already exists")
    session.refresh(row)
    return {**_serialize(session, Member(user=row, tenant_id=actor.tenant_id, role=payload.role)), "existing": existing}


def get_user(session, tenant_id, user_id) -> dict:
    return _serialize(session, _get_in_tenant(session, tenant_id, user_id))


def reset_password(session, actor: Member, user_id, payload) -> dict:
    target = _get_in_tenant(session, actor.tenant_id, user_id)
    # A reset asks for no current password: one's own goes through PUT /me/password, which does.
    if target.id == actor.id:
        raise HTTPException(
            status_code=409, detail="Change your own password with Change password, which asks for the current one"
        )
    _not_more_powerful(session, actor, target)
    _not_more_powerful_anywhere(session, actor, target)
    row = target.user
    row.password_hash = hash_password(payload.password)
    # A reset must also lock out whoever held the old one: counted up in the database, so a
    # password change committed meanwhile can't land on the same version and keep its session.
    row.session_version = User.session_version + 1
    session.commit()
    session.refresh(row)
    return _serialize(session, target)


def set_role(session, actor: Member, user_id, payload) -> dict:
    target = _get_in_tenant(session, actor.tenant_id, user_id)
    # Demoting yourself is the easy way to leave a tenant with nobody who can administer it.
    # With the self-delete guard and the not-more-powerful rule this makes a separate "last
    # admin" check unnecessary: whoever acts holds everything the target holds and is not the
    # target, so someone with that power remains.
    if target.id == actor.id:
        raise HTTPException(status_code=409, detail="You cannot change your own role")
    _not_more_powerful(session, actor, target)
    roles.role_for_grant(session, actor, payload.role)
    membership = session.get(Membership, (target.id, actor.tenant_id))
    membership.role = payload.role
    session.commit()
    return _serialize(session, Member(user=target.user, tenant_id=actor.tenant_id, role=payload.role))


def delete_user(session, tenant_id, user_id, actor: Member) -> None:
    # Out of this organization. The account itself goes only with its last organization: in
    # another one it is still someone's sign-in.
    target = _get_in_tenant(session, tenant_id, user_id)
    if target.id == actor.id:
        raise HTTPException(status_code=409, detail="You cannot delete yourself")
    _not_more_powerful(session, actor, target)
    # The membership first: a team taking this user in holds its lock (teams._member_ids), so by
    # the time it is gone that team's row is there for leave_all to remove.
    session.execute(delete(Membership).where(Membership.user_id == target.id, Membership.tenant_id == tenant_id))
    teams.leave_all(session, tenant_id, target.id)
    left = session.scalar(select(func.count()).select_from(Membership).where(Membership.user_id == target.id))
    if not left:
        session.delete(target.user)
    session.commit()
