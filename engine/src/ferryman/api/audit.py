import logging
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ferryman.api.connection_access import usable_connections
from ferryman.api.paging import DEFAULT_LIMIT, page
from ferryman.api.principal import Principal
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job, JobRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.role import Role
from ferryman.db.models.team import Team
from ferryman.utc import in_utc

log = logging.getLogger(__name__)


def _insert(db: Session, actor: Principal, action, target_type, target_id, target_name, detail):
    db.add(
        AuditEvent(
            tenant_id=actor.tenant_id,
            actor_id=actor.id,
            actor_kind=actor.kind,
            actor_name=actor.name,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            target_name=target_name,
            detail=detail,
        )
    )
    db.commit()


def record(db: Session, actor: Principal, action, target_type, target_id=None, target_name=None, detail=None) -> None:
    # Called by the route after the action has succeeded and committed, so it cannot share
    # that transaction: a crash between the two loses the event. A failure here is logged and
    # swallowed because the action already happened and failing the request would not undo it.
    try:
        _insert(db, actor, action, target_type, target_id, target_name, detail)
    except Exception:
        db.rollback()
        log.exception("audit event %s on %s %s was not recorded", action, target_type, target_id)


def changed_fields(body: BaseModel) -> dict:
    # Names only: an update carries passwords, and the log is readable by more people than
    # the secret store.
    return {"fields": sorted(body.model_dump(exclude_unset=True))}


_FIELDS = (
    "id",
    "actor_kind",
    "actor_name",
    "action",
    "target_type",
    "target_id",
    "target_name",
    "detail",
    "created_at",
)
# The targets that have a page of their own, and where to ask whether one is still there.
_PAGED_TARGETS: dict[str, Any] = {
    "pipeline": Pipeline,
    "connection": Connection,
    "role": Role,
    "team": Team,
    "job": Job,
    "job_run": JobRun,
}


def name_of(db: Session, tenant_id: uuid.UUID, kind: str, target_id: uuid.UUID) -> str | None:
    # The name an event keeps for something the route was given only the id of. A run has no name
    # of its own: its event is named for its pipeline, and a job run's for its job.
    # Read after the action succeeded, like `record`: a failure here is logged and the event is
    # recorded without the name, never raised.
    model = _PAGED_TARGETS[kind]
    try:
        return db.scalar(select(model.name).where(model.tenant_id == tenant_id, model.id == target_id))
    except Exception:
        db.rollback()
        log.exception("the name of %s %s could not be read for its audit event", kind, target_id)
        return None


def _page_of(event: AuditEvent) -> tuple[str, str] | None:
    # Whose page an event's target opens: its own, or for a run, which has none, its pipeline's.
    if event.target_type == "run":
        pipeline_id = (event.detail or {}).get("pipeline_id")
        return ("pipeline", pipeline_id) if isinstance(pipeline_id, str) else None
    if event.target_type in _PAGED_TARGETS and event.target_id:
        return (event.target_type, event.target_id)
    return None


def _existing(db: Session, tenant_id: uuid.UUID, events) -> set[tuple[str, str]]:
    # Which of a page's targets still exist, one query per kind of target: an event outlives
    # what it was about, and a link to a deleted pipeline would open "not found".
    asked: dict[str, set[uuid.UUID]] = {}
    for e in events:
        page_of = _page_of(e)
        if page_of is not None:
            try:
                asked.setdefault(page_of[0], set()).add(uuid.UUID(page_of[1]))
            except ValueError:
                pass
    found: set[tuple[str, str]] = set()
    for kind, ids in asked.items():
        model = _PAGED_TARGETS[kind]
        rows = db.scalars(select(model.id).where(model.tenant_id == tenant_id, model.id.in_(ids)))
        found.update((kind, str(i)) for i in rows)
    return found


def _usable(db: Session, viewer: Principal, events) -> dict[str, bool]:
    # Whether the caller may use each connection a page of events names: one restricted to
    # other teams opens no edit page for them, so its name must not be a link.
    ids = set()
    for e in events:
        if e.target_type == "connection" and e.target_id:
            try:
                ids.add(uuid.UUID(e.target_id))
            except ValueError:
                pass
    return usable_connections(db, viewer, ids)


def list_events(
    db: Session,
    tenant_id: uuid.UUID,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    action: str | None = None,
    actor: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    target: str | None = None,
    *,
    viewer: Principal,
) -> dict:
    limit, offset = page(limit, offset)
    filters = [AuditEvent.tenant_id == tenant_id]
    if action:
        filters.append(AuditEvent.action.startswith(action, autoescape=True))
    if actor:
        filters.append(AuditEvent.actor_name.icontains(actor, autoescape=True))
    if target:
        filters.append(AuditEvent.target_name.icontains(target, autoescape=True))
    if since is not None:
        filters.append(AuditEvent.created_at >= in_utc(since))
    if until is not None:
        filters.append(AuditEvent.created_at < in_utc(until))
    total = db.scalar(select(func.count()).select_from(AuditEvent).where(*filters))
    stmt = (
        select(AuditEvent)
        .where(*filters)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    events = list(db.scalars(stmt))
    existing = _existing(db, tenant_id, events)
    usable = _usable(db, viewer, events)
    items = [
        {
            **{f: getattr(e, f) for f in _FIELDS},
            "target_usable": usable.get(e.target_id or "") if e.target_type == "connection" else None,
            "target_exists": _page_of(e) in existing if _page_of(e) is not None else None,
        }
        for e in events
    ]
    return {"items": items, "total": total or 0}
