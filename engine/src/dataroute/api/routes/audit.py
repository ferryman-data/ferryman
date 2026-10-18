from fastapi import APIRouter, Depends, Query

from dataroute.api import audit as svc
from dataroute.api.deps import get_session, require
from dataroute.api.schemas import AuditEventOut

router = APIRouter()


@router.get("/audit", response_model=list[AuditEventOut])
def list_audit(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    action: str | None = None,
    user=Depends(require("audit:view")),
    db=Depends(get_session),
):
    return svc.list_events(db, user.tenant_id, limit, offset, action)
