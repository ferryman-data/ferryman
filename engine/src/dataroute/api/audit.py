import logging
import uuid

from sqlalchemy import func, select

from dataroute.db.models.audit import AuditEvent

log = logging.getLogger(__name__)


def _insert(db, actor, action, target_type, target_id, target_name, detail):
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


def record(db, actor, action, target_type, target_id=None, target_name=None, detail=None) -> None:
    # Called by the route after the action has succeeded and committed, so it cannot share
    # that transaction: a crash between the two loses the event. A failure here is logged and
    # swallowed because the action already happened and failing the request would not undo it.
    try:
        _insert(db, actor, action, target_type, target_id, target_name, detail)
    except Exception:
        db.rollback()
        log.exception("audit event %s on %s %s was not recorded", action, target_type, target_id)


def changed_fields(body) -> dict:
    # Names only: an update carries passwords, and the log is readable by more people than
    # the secret store.
    return {"fields": sorted(body.model_dump(exclude_unset=True))}


_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200


def list_events(db, tenant_id: uuid.UUID, limit=_DEFAULT_LIMIT, offset=0, action: str | None = None) -> dict:
    limit = max(1, min(limit, _MAX_LIMIT))
    offset = max(0, offset)
    filters = [AuditEvent.tenant_id == tenant_id]
    if action:
        filters.append(AuditEvent.action.startswith(action, autoescape=True))
    total = db.scalar(select(func.count()).select_from(AuditEvent).where(*filters))
    stmt = (
        select(AuditEvent)
        .where(*filters)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return {"items": list(db.scalars(stmt)), "total": total or 0}
