from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ferryman.api import audit as svc
from ferryman.api.deps import get_session, require
from ferryman.api.paging import DEFAULT_LIMIT
from ferryman.api.principal import Principal
from ferryman.api.schemas import AuditPage, FilterText

router = APIRouter()


@router.get("/audit", response_model=AuditPage)
def list_audit(
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    action: Annotated[str | None, Query(max_length=100), FilterText] = None,
    who: Annotated[str | None, Query(max_length=320), FilterText] = None,
    target: Annotated[str | None, Query(max_length=320), FilterText] = None,
    since: datetime | None = None,
    until: datetime | None = None,
    actor: Principal = Depends(require("audit:view")),
    db: Session = Depends(get_session),
):
    # `who` is part of the name of whoever acted (an email, or an API key's name), since `actor`
    # is the caller here; `target` is part of the name the event kept for what it was about;
    # `since` is inclusive and `until` exclusive.
    return svc.list_events(db, actor.tenant_id, limit, offset, action, who, since, until, target, viewer=actor)
