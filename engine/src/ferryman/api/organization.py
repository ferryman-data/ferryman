import uuid
from typing import cast

from sqlalchemy.orm import Session

from ferryman.db.models.tenant import Tenant


def rename(db: Session, tenant_id: uuid.UUID, name: str) -> dict:
    # A deployment is one organization: the tenant every user and key belongs to. There is no
    # creating or deleting one, only naming it.
    tenant = cast(Tenant, db.get(Tenant, tenant_id))
    tenant.name = name
    db.commit()
    return {"id": tenant.id, "name": tenant.name}
