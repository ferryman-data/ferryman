import uuid

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ferryman.api.membership import Member
from ferryman.db.models.membership import Membership
from ferryman.db.models.tenant import Tenant
from ferryman.enums import UserRole


def _free_name(db, name: str, ignore: uuid.UUID | None = None) -> str:
    # Unique across the deployment, whatever its case: someone in several organizations chooses
    # one by its name alone.
    same = db.scalars(select(Tenant.id).where(func.lower(Tenant.name) == name.lower()))
    if any(tenant_id != ignore for tenant_id in same):
        raise HTTPException(status_code=409, detail=f"An organization named {name} already exists")
    return name


def _commit(db, name: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"An organization named {name} already exists")


def rename(db, tenant_id, name: str) -> dict:
    tenant = db.get(Tenant, tenant_id)
    tenant.name = _free_name(db, name, ignore=tenant.id)
    _commit(db, name)
    return {"id": tenant.id, "name": tenant.name}


def create(db, actor: Member, name: str) -> dict:
    # Empty but for its maker, who is its Admin: nothing of the organization it was made from
    # comes with it. Nothing deletes one.
    tenant = Tenant(id=uuid.uuid4(), name=_free_name(db, name))
    db.add(tenant)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"An organization named {name} already exists")
    db.add(Membership(user_id=actor.id, tenant_id=tenant.id, role=UserRole.ADMIN.value))
    _commit(db, name)
    return {"id": tenant.id, "name": tenant.name}
