from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ferryman.api import audit
from ferryman.api import organization as svc
from ferryman.api.deps import get_session, require
from ferryman.api.principal import Principal
from ferryman.api.schemas import OrganizationOut, OrganizationUpdate

router = APIRouter()


@router.patch("/organization", response_model=OrganizationOut)
def rename(
    body: OrganizationUpdate,
    actor: Principal = Depends(require("organization:update")),
    db: Session = Depends(get_session),
):
    out = svc.rename(db, actor.tenant_id, body.name)
    audit.record(db, actor, "organization.update", "organization", out["id"], out["name"], audit.changed_fields(body))
    return out
