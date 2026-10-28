from fastapi import HTTPException

from dataroute.db.models.tenant import Tenant


def rename(db, tenant_id, name: str) -> dict:
    # A deployment is one organization: the tenant every user and key belongs to. There is no
    # creating or deleting one, only naming it.
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name the organization")
    tenant = db.get(Tenant, tenant_id)
    tenant.name = name
    db.commit()
    return {"id": tenant.id, "name": tenant.name}
