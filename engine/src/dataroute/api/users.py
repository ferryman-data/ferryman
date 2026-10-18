import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from dataroute.api.security import hash_password
from dataroute.db.models.user import User
from dataroute.enums import UserRole


def _role(value: str) -> UserRole:
    try:
        return UserRole(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid role: {value}")


def _serialize(u: User) -> dict:
    return {
        "id": u.id,
        "email": u.email,
        "tenant_id": u.tenant_id,
        "role": u.role.value if hasattr(u.role, "value") else u.role,
    }


def _get_in_tenant(session, tenant_id, user_id) -> User:
    row = session.get(User, user_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="User not found")
    return row


def list_users(session, tenant_id) -> list[dict]:
    rows = session.scalars(
        select(User).where(User.tenant_id == tenant_id).order_by(User.email)
    )
    return [_serialize(u) for u in rows]


def create_user(session, tenant_id, payload) -> dict:
    row = User(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        email=payload.email,
        password_hash=hash_password(payload.password),
        role=_role(payload.role),
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="A user with this email already exists")
    session.refresh(row)
    return _serialize(row)


def get_user(session, tenant_id, user_id) -> dict:
    return _serialize(_get_in_tenant(session, tenant_id, user_id))


def update_user(session, tenant_id, user_id, actor: User, payload) -> dict:
    row = _get_in_tenant(session, tenant_id, user_id)
    patch = payload.model_dump(exclude_unset=True)

    # Self-role protection: an admin demoting themselves is the easy way to leave a
    # tenant with no administrator. Together with the self-delete guard this makes a
    # separate "last admin" check unnecessary — the actor is always an admin, so acting
    # on anyone else always leaves at least one.
    if "role" in patch and row.id == actor.id:
        raise HTTPException(status_code=409, detail="You cannot change your own role")

    if "role" in patch:
        row.role = _role(patch["role"])
    if patch.get("password"):
        row.password_hash = hash_password(patch["password"])
        row.session_version += 1  # a reset must also lock out whoever held the old one

    session.commit()
    session.refresh(row)
    return _serialize(row)


def delete_user(session, tenant_id, user_id, actor: User) -> None:
    row = _get_in_tenant(session, tenant_id, user_id)
    if row.id == actor.id:
        raise HTTPException(status_code=409, detail="You cannot delete yourself")
    session.delete(row)
    session.commit()
