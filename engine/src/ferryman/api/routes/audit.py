from datetime import datetime

from fastapi import APIRouter, Depends, Query

from ferryman.api import audit as svc
from ferryman.api.deps import get_session, require
from ferryman.api.schemas import AuditPage

router = APIRouter()


@router.get("/audit", response_model=AuditPage)
def list_audit(
    limit: int = 50,
    offset: int = 0,
    action: str | None = Query(None, max_length=100),
    who: str | None = Query(None, max_length=320),
    since: datetime | None = None,
    until: datetime | None = None,
    actor=Depends(require("audit:view")),
    db=Depends(get_session),
):
    # `who` is part of the name of whoever acted (an email, or an API key's name), since `actor`
    # is the caller here; `since` is inclusive and `until` exclusive.
    return svc.list_events(db, actor.tenant_id, limit, offset, action, who, since, until, viewer=actor)
