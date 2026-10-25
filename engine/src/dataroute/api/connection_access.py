import uuid

from fastapi import HTTPException
from sqlalchemy import select

from dataroute.api.principal import API_KEY, Principal
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.role import Role
from dataroute.db.models.source_config import SourceConfig
from dataroute.enums import UserRole

_MODELS = (SourceConfig, DestinationConfig)


def can_use(actor: Principal, conn_id, access_roles: list | None) -> bool:
    # Using a connection sends its stored credentials wherever the request takes them: a test,
    # a table list, a schema created, a new pipeline. Viewing it, and operating the pipelines
    # already on it, don't, and are not gated here.
    if access_roles is None:
        return True
    if actor.kind == API_KEY:
        return str(conn_id) in actor.connection_ids
    role = actor.user.role
    return role == UserRole.ADMIN.value or role in access_roles


def require_use(db, actor: Principal, conn_id: uuid.UUID, *, referenced: bool = False) -> None:
    # referenced: an id from a request body, whose service answers an unknown one with a 400.
    for model in _MODELS:
        row = db.get(model, conn_id)
        if row is not None and row.tenant_id == actor.tenant_id:
            if not can_use(actor, row.id, row.access_roles):
                raise HTTPException(
                    status_code=403, detail=f"You don't have access to the connection '{row.name}'"
                )
            return
    if not referenced:
        raise HTTPException(status_code=404, detail="Connection not found")


def connection_exists(db, tenant_id, conn_id) -> bool:
    for model in _MODELS:
        row = db.get(model, uuid.UUID(str(conn_id)))
        if row is not None and row.tenant_id == tenant_id:
            return True
    return False


def role_options(db, tenant_id) -> list[dict]:
    # The roles a connection can be restricted to: Admin always has access, so it is not one.
    custom = db.scalars(select(Role).where(Role.tenant_id == tenant_id).order_by(Role.name))
    return [{"key": UserRole.MEMBER.value, "name": "Member"}] + [
        {"key": str(r.id), "name": r.name} for r in custom
    ]


def check_access_roles(db, tenant_id, access_roles: list | None) -> list | None:
    if access_roles is None:
        return None
    known = {option["key"] for option in role_options(db, tenant_id)}
    unknown = [key for key in access_roles if key not in known]
    if UserRole.ADMIN.value in unknown:
        raise HTTPException(status_code=400, detail="Admin always has access; list only the other roles")
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown roles: {', '.join(unknown)}")
    return sorted(set(access_roles))
