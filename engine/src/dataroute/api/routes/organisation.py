from fastapi import APIRouter, Depends

from dataroute.api import audit, organisation as svc
from dataroute.api.deps import get_session, require
from dataroute.api.schemas import OrganisationOut, OrganisationUpdate

router = APIRouter()


@router.patch("/organisation", response_model=OrganisationOut)
def rename(body: OrganisationUpdate, actor=Depends(require("organisation:update")), db=Depends(get_session)):
    out = svc.rename(db, actor.tenant_id, body.name)
    audit.record(db, actor, "organisation.update", "organisation", out["id"], out["name"], audit.changed_fields(body))
    return out
