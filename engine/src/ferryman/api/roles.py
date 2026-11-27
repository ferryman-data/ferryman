import uuid
from dataclasses import dataclass
from typing import cast

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ferryman.api.membership import Member
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.connection import Connection
from ferryman.db.models.membership import Membership
from ferryman.db.models.role import Role
from ferryman.enums import UserRole
from ferryman.permissions import (
    DESCRIPTIONS,
    IMPLIES,
    ROLE_PERMISSIONS,
    check_permission_set,
)

_BUILTIN = {
    UserRole.ADMIN.value: ("Admin", "Everything, including users and roles."),
    UserRole.MEMBER.value: ("Member", "Builds and runs pipelines; cannot change connections or users."),
}


@dataclass(frozen=True)
class RoleInfo:
    key: str
    name: str
    description: str | None
    permissions: frozenset[str]
    builtin: bool


def _builtin(key: str) -> RoleInfo | None:
    if key not in _BUILTIN:
        return None
    name, description = _BUILTIN[key]
    return RoleInfo(key, name, description, ROLE_PERMISSIONS[UserRole(key)], True)


def _info(row: Role) -> RoleInfo:
    return RoleInfo(str(row.id), row.name, row.description, frozenset(row.permissions), False)


def _row(db, tenant_id, key: str) -> Role | None:
    try:
        role_id = uuid.UUID(key)
    except ValueError:
        return None
    row = db.get(Role, role_id)
    return row if row is not None and row.tenant_id == tenant_id else None


def find_role(db, tenant_id, key: str) -> RoleInfo | None:
    builtin = _builtin(key)
    if builtin is not None:
        return builtin
    row = _row(db, tenant_id, key)
    return _info(row) if row is not None else None


def permissions_of(db, user: Member) -> frozenset[str]:
    # A role that no longer exists holds nothing: the default is deny.
    info = find_role(db, user.tenant_id, str(user.role))
    return info.permissions if info is not None else frozenset()


def role_name(db, user: Member) -> str:
    info = find_role(db, user.tenant_id, str(user.role))
    return info.name if info is not None else "No role"


def role_for_grant(db, actor: Member, key: str) -> RoleInfo:
    # Nobody hands out more than they hold: otherwise a user who may create users makes an
    # administrator of themselves.
    info = find_role(db, actor.tenant_id, key)
    if info is None:
        raise HTTPException(status_code=400, detail=f"Unknown role: {key}")
    _only_what_you_hold(db, actor, info.permissions)
    reaches_no_further(db, actor, info.key)
    return info


def reaches_no_further(db, actor: Member, role_key: str) -> None:
    # A role is also a grant of every connection and cloud credential restricted to it
    # (access_roles), which no permission shows. Putting someone in such a role, or taking over
    # an account that has it, would use credentials the actor was refused: someone allowed to
    # create users made a member of the role and signed in as them.
    mine = str(actor.role)
    if mine == UserRole.ADMIN.value or mine == role_key:
        return
    for model in (Connection, CloudCredential):
        restricted = db.scalars(
            select(model.access_roles).where(model.tenant_id == actor.tenant_id, model.access_roles.is_not(None))
        )
        for access in restricted:
            if (role_key == UserRole.ADMIN.value or role_key in access) and mine not in access:
                raise HTTPException(
                    status_code=403,
                    detail="That role can use connections or cloud credentials your role has no access to",
                )


def _only_what_you_hold(db, actor: Member, permissions) -> None:
    beyond = set(permissions) - permissions_of(db, actor)
    if beyond:
        raise HTTPException(
            status_code=403,
            detail=f"You can't grant what you don't hold: {', '.join(sorted(beyond))}",
        )


def _serialize(info: RoleInfo, user_count: int) -> dict:
    return {
        "id": info.key,
        "name": info.name,
        "description": info.description,
        "builtin": info.builtin,
        "permissions": sorted(info.permissions),
        "user_count": user_count,
    }


def _counts(db, tenant_id) -> dict[str, int]:
    rows = db.execute(
        select(Membership.role, func.count()).where(Membership.tenant_id == tenant_id).group_by(Membership.role)
    )
    return {str(role): n for role, n in rows}


def list_roles(db, tenant_id) -> list[dict]:
    counts = _counts(db, tenant_id)
    custom = db.scalars(select(Role).where(Role.tenant_id == tenant_id).order_by(Role.name))
    infos = [cast(RoleInfo, _builtin(k)) for k in _BUILTIN] + [_info(r) for r in custom]
    return [_serialize(i, counts.get(i.key, 0)) for i in infos]


def permission_catalog() -> list[dict]:
    return [
        {"permission": p, "description": DESCRIPTIONS[p], "implies": sorted(IMPLIES.get(p, ()))}
        for p in sorted(DESCRIPTIONS)
    ]


def _clean_name(db, tenant_id, name: str, ignore: uuid.UUID | None = None) -> str:
    taken = {r.lower() for r in (n for (n, _) in _BUILTIN.values())}
    others = db.scalars(select(Role.name).where(Role.tenant_id == tenant_id, Role.id != (ignore or uuid.uuid4())))
    taken |= {n.lower() for n in others}
    if name.lower() in taken:
        raise HTTPException(status_code=409, detail=f"A role named {name} already exists")
    return name


def _clean_permissions(permissions) -> list[str]:
    problems = check_permission_set(permissions)
    if problems:
        raise HTTPException(status_code=400, detail="; ".join(problems))
    return sorted(set(permissions))


def create_role(db, actor: Member, payload) -> dict:
    name = _clean_name(db, actor.tenant_id, payload.name)
    permissions = _clean_permissions(payload.permissions)
    _only_what_you_hold(db, actor, permissions)
    row = Role(
        id=uuid.uuid4(),
        tenant_id=actor.tenant_id,
        name=name,
        description=(payload.description or "").strip() or None,
        permissions=permissions,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A role named {name} already exists")
    return _serialize(_info(row), 0)


def _editable(db, actor: Member, key: str) -> Role:
    if key in _BUILTIN:
        raise HTTPException(status_code=409, detail="Built-in roles can't be changed")
    row = _row(db, actor.tenant_id, key)
    if row is None:
        raise HTTPException(status_code=404, detail="Role not found")
    # A role more powerful than yours is not yours to rewrite or remove.
    _only_what_you_hold(db, actor, row.permissions)
    return row


def update_role(db, actor: Member, key: str, payload) -> dict:
    row = _editable(db, actor, key)
    if str(row.id) == str(actor.role):
        raise HTTPException(status_code=409, detail="You can't change the role you hold")
    patch = payload.model_dump(exclude_unset=True)
    if patch.get("name") is not None:
        row.name = _clean_name(db, actor.tenant_id, patch["name"], ignore=row.id)
    if "description" in patch:
        row.description = (patch["description"] or "").strip() or None
    if "permissions" in patch:
        permissions = _clean_permissions(patch["permissions"])
        _only_what_you_hold(db, actor, permissions)
        row.permissions = permissions
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A role with this name already exists")
    db.refresh(row)
    return _serialize(_info(row), _counts(db, actor.tenant_id).get(str(row.id), 0))


def get_role(db, tenant_id, key: str) -> RoleInfo:
    info = find_role(db, tenant_id, key)
    if info is None:
        raise HTTPException(status_code=404, detail="Role not found")
    return info


def _restricted_to(db, tenant_id, key: str) -> list[str]:
    # What is restricted to the role, each named with its kind.
    out = []
    for model, kind in ((Connection, "connection"), (CloudCredential, "cloud credential")):
        rows = db.execute(
            select(model.name, model.access_roles)
            .where(model.tenant_id == tenant_id, model.access_roles.is_not(None))
            .order_by(model.name)
        )
        out += [f"{kind} {name}" for name, access in rows if key in access]
    return out


def delete_role(db, actor: Member, key: str) -> None:
    row = _editable(db, actor, key)
    n = _counts(db, actor.tenant_id).get(str(row.id), 0)
    if n:
        who = "1 user has" if n == 1 else f"{n} users have"
        raise HTTPException(status_code=409, detail=f"{who} this role. Give them another role first.")
    # Deleted while named there, its id stayed in the list, where no form could untick it (#266).
    restricted = _restricted_to(db, actor.tenant_id, str(row.id))
    if restricted:
        raise HTTPException(
            status_code=409,
            detail=f"Restricted to this role: {', '.join(restricted)}. Take the role off them first.",
        )
    db.delete(row)
    db.commit()
