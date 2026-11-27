from fastapi import APIRouter, Depends

from ferryman.api import audit
from ferryman.api import organization as svc
from ferryman.api.deps import get_session, require
from ferryman.api.schemas import OrganizationCreate, OrganizationOut, OrganizationUpdate

router = APIRouter()


@router.patch("/organization", response_model=OrganizationOut)
def rename(body: OrganizationUpdate, actor=Depends(require("organization:update")), db=Depends(get_session)):
    out = svc.rename(db, actor.tenant_id, body.name)
    audit.record(db, actor, "organization.update", "organization", out["id"], out["name"], audit.changed_fields(body))
    return out


@router.post("/organizations", response_model=OrganizationOut, status_code=201)
def create(body: OrganizationCreate, actor=Depends(require("organization:create")), db=Depends(get_session)):
    out = svc.create(db, actor.user, body.name)
    audit.record(db, actor, "organization.create", "organization", out["id"], out["name"])
    return out
