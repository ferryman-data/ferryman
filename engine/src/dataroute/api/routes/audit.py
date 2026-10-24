from fastapi import APIRouter, Depends

from dataroute.api import audit as svc
from dataroute.api.deps import get_session, require
from dataroute.api.schemas import AuditPage

router = APIRouter()


@router.get("/audit", response_model=AuditPage)
def list_audit(
    limit: int = 50,
    offset: int = 0,
    action: str | None = None,
    actor=Depends(require("audit:view")),
    db=Depends(get_session),
):
    return svc.list_events(db, actor.tenant_id, limit, offset, action)
